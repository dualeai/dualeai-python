"""The files of `ask()`, `next()` and `libraries.upload()`: opened, sent in parts, waited for, or refused."""

import asyncio
import io
import logging
import os
import random
import re
import tempfile
import threading
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import IO
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import StreamReader

from dualeai import (
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAISDK,
    FileData,
    FileInput,
    LibraryDocumentReceipt,
    LibraryUploadError,
    ProblemDetails,
)
from tests.support.libraries import DOCUMENTS, LIBRARY, ROOT, SIGNATURE, UPLOADS, Document, Libraries
from tests.support.live_task import TASKS, settled
from tests.support.platform import (
    CUT,
    Answer,
    OuterAnswer,
    OuterReply,
    OuterRequest,
    Platform,
    Received,
    Reply,
    problem,
    running_platform,
)
from tests.support.shared import QUICK, sdk_on

TASK = "contract-review-1"
MEBIBYTE = 1024 * 1024
WAITS = replace(QUICK, attempts=3, document_poll=timedelta(milliseconds=8))


@pytest.fixture
def libraries(platform: Platform) -> Libraries:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    return Libraries(platform)


@pytest.fixture
async def sdk(platform: Platform, libraries: Libraries) -> AsyncIterator[DualeAISDK]:
    async with sdk_on(platform, WAITS) as one:
        yield one


def text_file(text: str, filename: str = "a.txt") -> FileData:
    return FileData(text.encode(), filename)


def written(folder: Path, name: str, data: bytes) -> Path:
    path = folder / name
    path.write_bytes(data)
    return path


async def attach(sdk: DualeAISDK, platform: Platform, files: Sequence[FileInput]) -> list[dict[str, str]]:
    """Send the files with a Task, and give what the Task names."""
    await sdk.ask("Read them.", task_id=TASK, files=files)
    body = platform.bodies(TASKS)[-1]
    assert isinstance(body, dict)
    return body["attachments"]


async def refused(work: Awaitable[object]) -> LibraryUploadError:
    with pytest.raises(LibraryUploadError) as caught:
        await work
    return caught.value


def shown_by(error: BaseException) -> str:
    """All that a crash reporter shows of an error: its text, what caused it, and each local variable of each frame."""
    shown: list[str] = []
    left: list[BaseException | None] = [error]
    while left:
        one = left.pop()
        if one is None:
            continue
        shown += traceback.format_exception(one)
        for frame, _ in traceback.walk_tb(one.__traceback__):
            # The variables of the test itself hold what it looks for.
            if frame.f_code.co_filename != __file__:
                shown += [f"{name} = {value!r}" for name, value in frame.f_locals.items()]
        left += [one.__cause__, one.__context__, *(one.exceptions if isinstance(one, BaseExceptionGroup) else ())]
    return "\n".join(shown)


# What the developer gives


async def test_a_file_of_the_disk_arrives_whole_with_its_name_and_without_its_folder(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, tmp_path: Path
) -> None:
    content = random.randbytes(2 * libraries.part_bytes + 500)
    path = written(tmp_path, "2025.pdf", content)
    attachments = await attach(sdk, platform, [(path, "Contract in force"), path])
    assert libraries.paths == [f"agent/stock-desk/task/{TASK}"]
    described = {one.description: one for one in libraries.documents}
    assert {one.filename: one.content for one in libraries.documents} == {"2025.pdf": content}
    assert attachments == [
        {"key": described["Contract in force"].document_id, "filename": "2025.pdf", "description": "Contract in force"},
        {"key": described[None].document_id, "filename": "2025.pdf", "description": ""},
    ]
    assert str(tmp_path) not in repr([platform.received, [(one.path, one.headers) for one in platform.outer]])


class SlowToMove(io.BytesIO):
    """Gives another reader the time to move the position before the bytes are read."""

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        position = super().seek(offset, whence)
        time.sleep(0.002)
        return position


OPENED: dict[str, Callable[[Path], IO[bytes]]] = {
    "open": lambda path: path.open("rb"),
    "unbuffered": lambda path: path.open("rb", buffering=0),
    "in memory": lambda path: io.BytesIO(path.read_bytes()),
    "slow to move": lambda path: SlowToMove(path.read_bytes()),
    "small upload": lambda path: spooled(path, max_size=MEBIBYTE),
    "large upload": lambda path: spooled(path, max_size=1),
}


def spooled(path: Path, *, max_size: int) -> IO[bytes]:
    """Give the file that a web framework gives: in memory when it is small, on the disk above `max_size`."""
    upload = tempfile.SpooledTemporaryFile(max_size=max_size)  # noqa: SIM115 -- the test closes it
    upload.write(path.read_bytes())
    return upload


@pytest.mark.parametrize("form", OPENED)
async def test_an_open_file_arrives_whole_from_its_start_and_stays_open(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, tmp_path: Path, form: str
) -> None:
    content = random.randbytes(9 * libraries.part_bytes + 1)
    with OPENED[form](written(tmp_path, "scan.pdf", content)) as file:
        file.seek(17)
        given = FileData(data=file, filename="/home/me/private/scan.pdf", description="A scan")
        [attachment] = await attach(sdk, platform, [given])
        assert not file.closed
    assert (attachment["filename"], attachment["description"]) == ("scan.pdf", "A scan")
    assert libraries.content_of(attachment["key"]) == content


async def test_one_open_file_that_several_calls_send_at_once_arrives_whole_from_each(
    libraries: Libraries, sdk: DualeAISDK
) -> None:
    content = random.randbytes(3 * MEBIBYTE + 1)
    libraries.part_bytes = MEBIBYTE
    upload = FileData(SlowToMove(content), "scan.pdf")
    await asyncio.gather(*(sdk.libraries.upload(LIBRARY, [upload]) for _ in range(4)))
    assert [one.content == content for one in libraries.documents] == [True] * 4


async def test_a_call_that_is_given_up_reads_no_more_of_a_large_file(libraries: Libraries, sdk: DualeAISDK) -> None:
    reading, given_up = threading.Event(), threading.Event()
    pieces = 0

    class Large(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            nonlocal pieces
            if size:
                pieces += 1
                reading.set()
                given_up.wait(10)
            return super().read(size)

    sending = asyncio.create_task(sdk.libraries.upload(LIBRARY, [FileData(Large(bytes(5 * MEBIBYTE)), "film.mov")]))
    await asyncio.to_thread(reading.wait, 10)
    sending.cancel()
    assert isinstance(await settled(sending), asyncio.CancelledError)
    given_up.set()
    # Waits for the threads, as the end of the process does.
    await asyncio.get_running_loop().shutdown_default_executor()
    assert pieces == 1
    assert not libraries.documents


async def test_a_large_open_file_is_never_read_whole(libraries: Libraries, sdk: DualeAISDK) -> None:
    asked: list[int] = []

    class Large(io.BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            asked.append(len(self.getvalue()) if size is None or size < 0 else size)
            return super().read(size)

    content = random.randbytes(5 * MEBIBYTE)
    libraries.part_bytes = len(content)
    await sdk.libraries.upload(LIBRARY, [FileData(Large(content), "film.mov")])
    assert libraries.documents[0].content == content
    assert max(asked) <= MEBIBYTE


async def test_the_name_is_the_last_part_whichever_computer_wrote_it(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    names = ["/home/me/private/scan.pdf", "C:\\Users\\me\\scan.pdf", "scan.pdf/", "relevé été.pdf"]
    attachments = await attach(sdk, platform, [text_file("x", name) for name in names])
    assert [one["filename"] for one in attachments] == ["scan.pdf", "scan.pdf", "scan.pdf", "relevé été.pdf"]


class AsyncUpload:
    """What a web framework gives a handler. The file is its attribute `file`."""

    file = io.BytesIO(b"a")

    async def read(self, size: int = -1) -> bytes:
        return self.file.read(size)

    async def seek(self, offset: int) -> None:
        self.file.seek(offset)


NO_FILES: list[tuple[object, type[Exception], str]] = [
    ("private.txt", TypeError, 'files[1] is not a file: give Path("…"), (Path("…"), "what it is"), or FileData('),
    (b"private", TypeError, "files[1] is not a file"),
    ({"path": "private.txt"}, TypeError, "files[1] is not a file"),
    (("private.txt", "Private"), TypeError, "files[1] is not a file"),
    ((FileData(b"a", "a.txt"), "Lost if it were taken"), TypeError, "files[1] is not a file"),
    (None, TypeError, "files[1] is not a file"),
    ([], TypeError, "files[1] is not a file"),
    (io.BytesIO(b"a"), TypeError, "files[1] is not a file"),
    ((Path("a.txt"), 3), TypeError, '"files[1].description" is refused'),
    ((Path("a.txt"), "x" * 501), ValueError, "at most 500 characters"),
    (FileData("private", "a.txt"), TypeError, "files[1].data is not bytes or an open file"),  # ty: ignore[invalid-argument-type] -- the fault itself
    (FileData(Path("a.txt"), "a.txt"), TypeError, "files[1].data is not bytes or an open file"),  # ty: ignore[invalid-argument-type] -- the fault itself
    (FileData(AsyncUpload(), "a.txt"), TypeError, 'give the "file" of an upload'),  # ty: ignore[invalid-argument-type] -- the fault itself
    (FileData(b"a", ""), TypeError, "files[1] has no filename"),
    (FileData(b"a", "/"), TypeError, "files[1] has no filename"),
    (FileData(b"a", None), TypeError, "files[1] has no filename"),  # ty: ignore[invalid-argument-type] -- the fault itself
    (FileData(b"a", "x" * 501), ValueError, '"files[1].filename" is refused: String should have at most 500'),
    (FileData(b"a", "a.txt", "x" * 501), ValueError, '"files[1].description" is refused: String should have at most'),
]


@pytest.mark.parametrize(("given", "kind", "says"), NO_FILES)
async def test_what_is_no_file_is_refused_before_anything_leaves_and_says_what_to_write(
    platform: Platform, sdk: DualeAISDK, given: object, kind: type[Exception], says: str
) -> None:
    files = [text_file("good"), given]
    calls: list[Callable[[], Awaitable[object]]] = [
        lambda: sdk.ask("Read them.", files=files),  # ty: ignore[invalid-argument-type] -- the fault itself
        lambda: sdk.libraries.upload(LIBRARY, files),  # ty: ignore[invalid-argument-type] -- the fault itself
    ]
    for call in calls:
        with pytest.raises(kind) as wrong:
            await call()
        assert says in str(wrong.value)
        assert "private" not in str(wrong.value)
    assert not platform.outer


@pytest.mark.parametrize("files", [text_file("a"), Path("a.txt"), "a.txt", {Path("a.txt")}, b"a"])
async def test_files_takes_a_list(platform: Platform, sdk: DualeAISDK, files: object) -> None:
    with pytest.raises(TypeError, match='"files" takes a list, such as'):
        await sdk.libraries.upload(LIBRARY, files)  # ty: ignore[invalid-argument-type] -- the fault itself
    assert not platform.outer


OPENED_AS_TEXT: dict[str, Callable[[Path], IO[str]]] = {
    "open": lambda path: path.open(encoding="utf-8"),
    "in memory": lambda path: io.StringIO("text"),
    "temporary": lambda path: tempfile.NamedTemporaryFile("w+"),  # noqa: SIM115 -- the test closes it
    "upload": lambda path: tempfile.SpooledTemporaryFile(mode="w+"),  # noqa: SIM115 -- the test closes it
}


@pytest.mark.parametrize("form", OPENED_AS_TEXT)
async def test_a_file_opened_as_text_is_refused_with_what_to_write(
    platform: Platform, sdk: DualeAISDK, tmp_path: Path, form: str
) -> None:
    # The first bytes of a PDF are no text: reading them that way fails too.
    path = written(tmp_path, "a.pdf", b"%PDF-1.7\n%\xe2\xe3\xcf\xd3")
    with OPENED_AS_TEXT[form](path) as file, pytest.raises(TypeError) as wrong:
        await sdk.libraries.upload(LIBRARY, [FileData(file, "a.pdf")])  # ty: ignore[invalid-argument-type] -- the fault itself
    assert str(wrong.value).startswith('files[0].data is not bytes or an open file: open it with "rb"')
    assert not platform.outer


async def test_a_path_that_gives_no_file_sends_nothing_and_the_error_names_the_file_alone(
    platform: Platform, sdk: DualeAISDK, tmp_path: Path
) -> None:
    folder = tmp_path / "reports"
    folder.mkdir()
    # Whoever opens this one waits until somebody writes in it.
    os.mkfifo(tmp_path / "pipe")
    wrong = {
        tmp_path / "none.pdf": '"none.pdf": the file cannot be read (ENOENT). Check its path, its permissions,',
        written(tmp_path, "a.txt", b"a") / "b.txt": '"b.txt": the file cannot be read (ENOTDIR). Check its path,',
        folder: '"reports": this is a folder or a device, not a file.',
        Path("/dev/null"): '"null": this is a folder or a device, not a file.',
        tmp_path / "pipe": '"pipe": this is a folder or a device, not a file.',
        written(tmp_path, "none.txt", b""): '"none.txt": the file is empty.',
    }
    for path, says in wrong.items():
        async with asyncio.timeout(10):
            error = await refused(attach(sdk, platform, [text_file("good"), path]))
        assert str(error).startswith(says)
        assert str(tmp_path) not in "".join(traceback.format_exception(error)).split("Error: ")[-1]
        assert (error.filename, error.task_id, error.retryable) == (path.name, TASK, False)
        assert error.completed_receipts == ()
        assert (error.__cause__, error.__context__) == (None, None)
    assert not platform.outer


async def test_an_open_pipe_or_a_closed_file_is_refused_without_a_wait(
    platform: Platform, sdk: DualeAISDK, tmp_path: Path
) -> None:
    out, into = os.pipe()
    closed = written(tmp_path, "a.txt", b"a").open("rb")
    closed.close()
    with open(out, "rb") as pipe, open(into, "wb"):  # noqa: ASYNC230 -- a pipe opens at once
        for file in (pipe, closed):
            async with asyncio.timeout(10):
                error = await refused(sdk.libraries.upload(LIBRARY, [FileData(file, "a.txt")]))
            assert str(error).startswith('"a.txt": the file cannot be read. Open it with "rb", give it before')
    assert not platform.outer


async def test_an_empty_list_of_files_creates_no_library(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    assert await attach(sdk, platform, []) == []
    assert [one.path for one in platform.received] == [TASKS]
    assert await sdk.libraries.upload(LIBRARY, []) == ()


async def test_a_file_travels_before_its_task_also_with_next(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    first = await sdk.ask("Read it.", task_id=TASK, files=[text_file("one")])
    for _ in range(2):
        # Sent again under the same ID, its file is there already.
        await first.next("And this one?", task_id="contract-review-2", files=[text_file("two", "b.txt")])
    assert libraries.uploads == 2
    first_path, *paths = libraries.paths
    assert first_path == "agent/stock-desk/task/contract-review-1"
    assert set(paths) == {"agent/stock-desk/task/contract-review-2"}
    steps = [(one.method, one.path.partition("?")[0]) for one in platform.received]
    end = steps.index(("POST", TASKS)) + 1
    assert steps[:end] == [
        ("POST", ROOT),
        ("GET", DOCUMENTS),
        ("POST", UPLOADS),
        ("POST", DOCUMENTS),
        *[("GET", DOCUMENTS)] * 2,
        ("POST", TASKS),
    ]
    assert steps[-1] == ("POST", TASKS)


async def test_the_new_library_of_a_task_whose_id_the_sdk_made_is_not_listed(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    libraries.look = lambda document: setattr(document, "status", "ready")
    await sdk.ask("Read it.", files=[text_file("one")])
    steps = [(one.method, one.path.partition("?")[0]) for one in platform.received]
    assert steps == [("POST", ROOT), ("POST", UPLOADS), ("POST", DOCUMENTS), ("GET", DOCUMENTS), ("POST", TASKS)]


# The parts


@pytest.mark.parametrize(
    "fault",
    [
        CUT,
        OuterReply(408),
        OuterReply(429),
        OuterReply(500),
        OuterReply(503),
        OuterReply(507),
        *(
            OuterReply(400, f"<Error><Code>{word}</Code><Message>x</Message></Error>".encode())
            for word in ("RequestTimeout", "IncompleteBody", "ClientDisconnect")
        ),
    ],
)
async def test_a_part_that_is_lost_or_refused_for_a_moment_is_sent_again(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, fault: OuterAnswer
) -> None:
    answers = iter([fault])
    platform.intercept(lambda one: next(answers, None) if one.method == "PUT" else None)
    [receipt] = await sdk.libraries.upload(LIBRARY, [text_file("12 units")])
    assert libraries.content_of(receipt.document_id) == b"12 units"
    assert (libraries.uploads, libraries.parts) == (1, 2)


async def test_a_part_waits_after_too_many_requests(platform: Platform, libraries: Libraries) -> None:
    times: list[float] = []

    def crowded(one: OuterRequest) -> OuterAnswer:
        if one.method != "PUT":
            return None
        times.append(time.monotonic())
        return OuterReply(429) if len(times) == 1 else None

    platform.intercept(crowded)
    async with sdk_on(platform, replace(WAITS, crowded_wait=timedelta(milliseconds=50))) as sdk:
        await sdk.libraries.upload(LIBRARY, [text_file("a")])
    assert times[1] - times[0] >= 0.05


async def test_a_part_is_given_up_after_the_last_try(platform: Platform, libraries: Libraries, sdk: DualeAISDK) -> None:
    platform.intercept(lambda one: OuterReply(503) if one.method == "PUT" else None)
    error = await refused(sdk.libraries.upload(LIBRARY, [text_file("a")]))
    assert str(error) == '"a.txt": the file storage answered HTTP 503.'
    assert (error.retryable, error.code, error.task_id) == (True, None, None)
    assert libraries.parts == WAITS.attempts
    assert not platform.bodies(DOCUMENTS)


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (OuterReply(403, b"<Error><Code>AccessDenied</Code></Error>"), "the file storage answered HTTP 403."),
        (OuterReply(400, b"<Error><Code>InvalidDigest</Code></Error>"), "the file storage answered HTTP 400."),
        (OuterReply(200), 'the file storage gave no "ETag" for a part. Check any proxy or firewall on the way.'),
        (OuterReply(200, headers={"ETag": ""}), 'the file storage gave no "ETag" for a part.'),
    ],
)
async def test_a_part_that_is_refused_ends_the_file_at_once_with_the_parts_that_wait(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, answer: OuterReply, says: str
) -> None:
    platform.intercept(lambda one: answer if one.method == "PUT" else None)
    large = FileData(bytes(40 * libraries.part_bytes), "a.txt")
    error = await refused(sdk.libraries.upload(LIBRARY, [large]))
    assert str(error).startswith(f'"a.txt": {says}')
    assert not error.retryable
    # One more request, which gives time to the parts that nothing would have stopped.
    await sdk.ask("Nothing to read.")
    assert libraries.parts < 20
    assert not platform.bodies(DOCUMENTS)


async def test_a_storage_that_refuses_a_part_on_its_way_is_heard_at_once(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    tries = 0

    async def refuses(reader: StreamReader, size: int) -> OuterReply:
        nonlocal tries
        tries += 1
        await reader.read(1)
        return OuterReply(403)

    libraries.part_bytes = 16 * MEBIBYTE
    platform.take = refuses
    error = await refused(sdk.libraries.upload(LIBRARY, [FileData(bytes(16 * MEBIBYTE), "film.mov")]))
    assert str(error) == '"film.mov": the file storage answered HTTP 403.'
    assert tries == 1


async def test_no_redirect_of_the_storage_is_followed(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    for status in (301, 303, 307, 308):
        elsewhere = OuterReply(status, headers={"Location": f"{platform.endpoint}/elsewhere", "ETag": '"0"'})
        platform.intercept(lambda one, answer=elsewhere: answer if one.path.startswith("/storage/") else None)
        error = await refused(sdk.libraries.upload(LIBRARY, [text_file("a")]))
        assert str(error) == f'"a.txt": the file storage answered HTTP {status}.'
    assert [one.path for one in platform.outer if one.path.startswith("/elsewhere")] == []
    assert not libraries.documents


async def test_a_slow_line_has_all_the_time_that_it_needs_while_the_storage_takes_something(
    platform: Platform, libraries: Libraries
) -> None:
    async def slowly(reader: StreamReader, size: int) -> bytes:
        taken = b""
        for _ in range(4):
            # Enough for the SDK to send more each time: Linux holds several megabytes by itself.
            taken += await reader.readexactly(size // 4)
            await asyncio.sleep(0.6)
        return taken

    content = random.randbytes(32 * MEBIBYTE)
    libraries.part_bytes = len(content)
    platform.take = slowly
    # In all, more than each limit.
    limit = timedelta(seconds=2)
    async with sdk_on(platform, replace(WAITS, silence=limit, call=limit)) as sdk:
        [receipt] = await sdk.libraries.upload(LIBRARY, [FileData(content, "film.mov")])
    assert libraries.content_of(receipt.document_id) == content
    assert libraries.parts == 1


async def test_a_storage_that_takes_nothing_ends_the_part(platform: Platform, libraries: Libraries) -> None:
    async def takes_nothing(reader: StreamReader, size: int) -> bytes:
        await asyncio.Event().wait()
        return b""

    # More than the connection holds by itself.
    libraries.part_bytes = 16 * MEBIBYTE
    platform.take = takes_nothing
    async with (
        sdk_on(platform, replace(WAITS, attempts=2, silence=timedelta(seconds=0.2))) as sdk,
        asyncio.timeout(10),
    ):
        error = await refused(sdk.libraries.upload(LIBRARY, [FileData(bytes(16 * MEBIBYTE), "film.mov")]))
    assert "within 0.2 s" in str(error)
    assert error.retryable


async def test_a_storage_that_never_opens_the_connection_ends_the_part(
    platform: Platform, libraries: Libraries
) -> None:
    async def says_nothing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(says_nothing, "127.0.0.1", 0)
    libraries.storage = f"https://localhost:{server.sockets[0].getsockname()[1]}/storage"
    async with (
        server,
        sdk_on(platform, replace(WAITS, attempts=2, silence=timedelta(seconds=0.2))) as sdk,
        asyncio.timeout(10),
    ):
        error = await refused(sdk.libraries.upload(LIBRARY, [text_file("a")]))
    assert "within 0.2 s" in str(error)


def rewritten(path: Path) -> None:
    size = path.stat().st_size
    path.write_bytes(bytes(size))


def longer(path: Path) -> None:
    with path.open("ab") as file:
        file.write(b"one more line")


CHANGES: dict[str, tuple[Callable[[Path], object], str]] = {
    "longer": (longer, "the file changed while it was read. Send it again once nothing writes to it."),
    "shorter": (lambda path: os.truncate(path, 5), "the file changed while it was read. Send it again once nothing"),
    "rewritten": (rewritten, "the file changed while it was read. Send it again once nothing writes to it."),
    "gone": (Path.unlink, "the file cannot be read (ENOENT). Check its path, its permissions, and that nothing"),
}


@pytest.mark.parametrize("change", CHANGES)
async def test_a_file_that_changes_while_a_part_travels_creates_no_document(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, tmp_path: Path, change: str
) -> None:
    path = written(tmp_path, "sales.csv", random.randbytes(16 * MEBIBYTE))
    do, says = CHANGES[change]

    async def begins(reader: StreamReader, size: int) -> bytes:
        await reader.readexactly(1)
        do(path)
        await reader.readexactly(size - 1)
        raise AssertionError("the part arrived whole")

    libraries.part_bytes = 16 * MEBIBYTE
    platform.take = begins
    async with asyncio.timeout(20):
        error = await refused(sdk.libraries.upload(LIBRARY, [path]))
    assert str(error).startswith(f'"sales.csv": {says}')
    assert not error.retryable
    assert not platform.bodies(DOCUMENTS)


async def test_an_open_file_that_changes_before_its_first_part_creates_no_document(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, tmp_path: Path
) -> None:
    path = written(tmp_path, "sales.csv", b"12 units")

    def changed(request: Received) -> Reply:
        rewritten(path)
        return libraries.open_upload(request)

    platform.on("libraries", "POST", UPLOADS, changed)
    with path.open("rb") as file:
        error = await refused(sdk.libraries.upload(LIBRARY, [FileData(file, "sales.csv")]))
    assert str(error).startswith('"sales.csv": the file changed while it was read.')
    assert libraries.parts == 0


class Crowd:
    """Holds whoever comes until nobody else does, and notes how many were there at once."""

    def __init__(self) -> None:
        self.most = 0
        self._now = 0
        self._last = 0.0

    async def pass_through(self) -> None:
        self._now += 1
        self.most = max(self.most, self._now)
        self._last = time.monotonic()
        while time.monotonic() < self._last + 0.05:  # noqa: ASYNC110 -- nothing says that nobody else comes
            await asyncio.sleep(0.01)
        self._now -= 1


async def test_one_client_sends_some_parts_at_once_and_never_all_of_them_whatever_it_sends(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    crowd = Crowd()

    async def part(one: OuterRequest) -> OuterAnswer:
        if one.method == "PUT":
            await crowd.pass_through()
        return None

    platform.intercept(part)
    files = [FileData(random.randbytes(5 * libraries.part_bytes), f"{number}.bin") for number in range(4)]
    async with asyncio.timeout(20):
        await asyncio.gather(sdk.libraries.upload(LIBRARY, files[:2]), attach(sdk, platform, files[2:]))
    assert len(libraries.documents) == 4
    assert 1 < crowd.most < 20


async def test_one_call_sends_some_files_at_once_and_never_all_of_them(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    crowd = Crowd()

    async def add(request: Received) -> Reply:
        await crowd.pass_through()
        return libraries.add(request)

    platform.on("libraries", "POST", DOCUMENTS, add)
    async with asyncio.timeout(20):
        await sdk.libraries.upload(LIBRARY, [text_file(str(number)) for number in range(20)])
    assert len(libraries.documents) == 20
    assert 1 < crowd.most < 20


# The address of the storage


async def unreachable_storage() -> str:
    async with running_platform() as gone:
        return f"{gone.endpoint}/storage"


FAULTS: dict[str, type[Exception]] = {
    "cut": LibraryUploadError,
    "refused": LibraryUploadError,
    "no HTTP": LibraryUploadError,
    "unreachable": LibraryUploadError,
    "file changed": LibraryUploadError,
    "unreadable answer": LibraryUploadError,
    "no permission": DualeAIAuthError,
    "closed": LibraryUploadError,
    "given up": TimeoutError,
}


@pytest.mark.parametrize("fault", FAULTS)
async def test_the_address_of_the_storage_stands_in_no_error_and_no_log(
    platform: Platform,
    libraries: Libraries,
    sdk: DualeAISDK,
    *,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fault: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    path = written(tmp_path, "a.txt", b"12 units")
    arrived = asyncio.Event()

    async def answer(one: OuterRequest) -> OuterAnswer:
        if one.method != "PUT":
            return None
        arrived.set()
        if fault in ("given up", "closed"):
            await asyncio.Event().wait()
        no_http = OuterReply(200, headers={"no name": ""})
        return {"cut": CUT, "no HTTP": no_http, "no permission": None}.get(fault, OuterReply(403))

    def opened(request: Received) -> Reply:
        if fault == "file changed":
            rewritten(path)
        reply = libraries.open_upload(request)
        if fault == "unreadable answer" and isinstance(reply.json, dict):
            return replace(reply, json={**reply.json, "upload_id": 3})
        return reply

    platform.intercept(answer)
    platform.on("libraries", "POST", UPLOADS, opened)
    if fault == "no permission":
        refusal = Reply(403, problem(403, "AUTHORIZATION_FAILED", "library:write is missing"))
        platform.on("libraries", "POST", DOCUMENTS, lambda _: refusal)
    if fault == "unreachable":
        libraries.storage = await unreachable_storage()

    limit = asyncio.timeout(None)

    async def send() -> None:
        async with limit:
            await sdk.libraries.upload(LIBRARY, [path])

    sending = asyncio.create_task(send())
    if fault in ("given up", "closed"):
        await arrived.wait()
    if fault == "given up":
        limit.reschedule(asyncio.get_running_loop().time())
    elif fault == "closed":
        await sdk.close()
    with pytest.raises(FAULTS[fault]) as caught:
        await sending
    # A handler can also read what the text of a record was made of.
    logged = [one for record in caplog.records for one in (record.args if isinstance(record.args, tuple) else ())]
    errors = [one for one in (caught.value, *logged) if isinstance(one, BaseException)]
    shown = "\n".join([*map(shown_by, errors), *(record.getMessage() for record in caplog.records)])
    assert SIGNATURE not in shown
    assert not re.search(r"localhost:\d+/storage", shown)


# The same request, sent again


async def test_the_same_request_sent_again_uploads_nothing_and_says_the_same(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK, tmp_path: Path
) -> None:
    content = random.randbytes(libraries.part_bytes + 1)
    files = [(written(tmp_path, "2025.pdf", content), "Contract in force"), FileData(content, "copy.pdf")]
    first = await attach(sdk, platform, files)
    sent = (libraries.uploads, libraries.parts)
    assert await attach(sdk, platform, files) == first
    assert (libraries.uploads, libraries.parts) == sent == (2, 4)


async def test_only_the_file_that_is_new_or_different_is_sent_again(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    kept, _ = await attach(sdk, platform, [text_file("same", "same.txt"), text_file("old!", "b.txt")])
    assert libraries.uploads == 2
    files = [text_file("new!", "b.txt"), text_file("same", "c.txt"), text_file("same", "same.txt")]
    attachments = await attach(sdk, platform, files)
    assert libraries.uploads == 4
    assert attachments[2] == kept
    assert [libraries.content_of(one["key"]) for one in attachments] == [b"new!", b"same", b"same"]


async def test_a_file_that_failed_is_sent_again_only_when_the_same_bytes_can_succeed(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    files = [text_file("bytes", "scan.pdf")]
    libraries.refuse("scan.pdf", "DOCUMENT_PROCESSING_FAILED", "A fault in Duale AI caused it.", retryable=True)
    assert (await refused(attach(sdk, platform, files))).retryable
    assert (await refused(attach(sdk, platform, files))).retryable
    assert libraries.uploads == 2
    # From now on, the documents that are there say that these bytes will never be read.
    libraries.refuse("scan.pdf", "ENCRYPTED_DOCUMENT", "It is protected by a password.", retryable=False)
    error = await refused(attach(sdk, platform, files))
    assert (error.code, error.retryable) == ("ENCRYPTED_DOCUMENT", False)
    assert libraries.uploads == 2


async def test_each_page_of_a_library_is_asked_for_as_large_as_duale_ai_gives_it(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    files = [text_file("one"), text_file("two")]
    first = await attach(sdk, platform, files)
    assert await attach(sdk, platform, files) == first
    asked = [
        parse_qs(urlsplit(one.path).query)
        for one in platform.received
        if (one.method, one.path.partition("?")[0]) == ("GET", DOCUMENTS)
    ]
    # The documentation of `list_documents()` gives this limit. This platform puts one document on each page.
    assert {tuple(one["limit"]) for one in asked} == {("500",)}
    assert {"cursor" in one for one in asked} == {True, False}


CONFLICT = Reply(409, problem(409, "CONFLICT", "Document initial upload is terminal; start a new upload session"))


async def test_a_document_whose_receipt_was_lost_is_found(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    libraries.refuse("a.txt", "DOCUMENT_PROCESSING_FAILED", "A fault in Duale AI caused it.", retryable=True)
    await refused(attach(sdk, platform, [text_file("a")]))
    # The document of the first try stays there, failed. The one of this try is read.
    [old] = libraries.documents

    def look(document: Document) -> None:
        document.status = "failed" if document is old else "ready"

    libraries.look = look
    tries = 0

    def lost_then_refused(request: Received) -> Answer:
        nonlocal tries
        tries += 1
        if tries > 1:
            return CONFLICT
        libraries.add(request)
        return CUT

    platform.on("libraries", "POST", DOCUMENTS, lost_then_refused)
    [attachment] = await attach(sdk, platform, [text_file("a")])
    assert (tries, libraries.uploads) == (2, 2)
    assert attachment["key"] == libraries.documents[1].document_id


async def test_another_conflict_stays_an_error(platform: Platform, libraries: Libraries, sdk: DualeAISDK) -> None:
    platform.on("libraries", "POST", DOCUMENTS, lambda _: CONFLICT)
    for call in (attach(sdk, platform, [text_file("a")]), sdk.libraries.upload(LIBRARY, [text_file("a")])):
        error = await refused(call)
        assert error.code == "CONFLICT"
        assert str(error).startswith('"a.txt": Duale AI refused the request. Document initial upload is terminal;')


# Until they are read


async def test_the_task_leaves_once_every_document_is_ready(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    looks: dict[str, int] = {}
    last = {"a.txt": 2, "b.txt": 5}

    def look(document: Document) -> None:
        name = document.filename
        looks[name] = looks.get(name, 0) + 1
        document.status = "ready" if looks[name] >= last[name] else "a_word_of_a_later_version"

    libraries.look = look
    attachments = await attach(sdk, platform, [text_file("a", "a.txt"), text_file("b", "b.txt")])
    assert [one["filename"] for one in attachments] == ["a.txt", "b.txt"]
    # One reading of the whole list each time, not one for each document.
    assert looks == {"a.txt": 5, "b.txt": 5}


async def test_a_document_that_cannot_be_read_gives_its_name_its_code_and_the_files_that_arrived(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    detail = "The file is protected by a password, so Duale AI cannot read it. Remove the protection."
    libraries.refuse("scan.pdf", "A_CODE_OF_A_LATER_VERSION", detail, retryable=False)
    names = ["a.txt", "scan.pdf", "c.txt"]
    error = await refused(attach(sdk, platform, [text_file(name, name) for name in names]))
    assert str(error) == f'"scan.pdf": {detail}'
    assert (error.filename, error.code) == ("scan.pdf", "A_CODE_OF_A_LATER_VERSION")
    assert (error.task_id, error.retryable, error.trace_id) == (TASK, False, "0af7651916cd43dd8448eb211c80319c")
    assert isinstance(error.problem_details, ProblemDetails)
    assert error.problem_details.status == 422
    ids = {one.filename: one.document_id for one in libraries.documents}
    assert error.completed_receipts == tuple(
        LibraryDocumentReceipt(document_id=ids[name], library_id=LIBRARY, filename=name) for name in ("a.txt", "c.txt")
    )
    assert not platform.bodies(TASKS)


async def test_a_document_that_somebody_deletes_in_the_meantime_is_an_error_and_not_an_endless_wait(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    libraries.look = lambda _: libraries.documents.clear()
    async with asyncio.timeout(10):
        error = await refused(attach(sdk, platform, [text_file("a")]))
    assert str(error) == '"a.txt": the document was deleted before Duale AI had read it.'
    assert error.retryable


# The end of a call


async def test_a_file_that_cannot_be_sent_gives_those_that_arrived_also_the_one_on_its_way(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    created, was_refused = asyncio.Event(), asyncio.Event()

    async def slow_receipt(request: Received) -> Reply:
        receipt = libraries.add(request)
        created.set()
        # The other file is refused while this receipt is on its way.
        await was_refused.wait()
        await asyncio.sleep(0.03)
        return receipt

    async def answer(one: OuterRequest) -> OuterAnswer:
        if one.method != "PUT" or one.body == b"arrives":
            return None
        await created.wait()
        was_refused.set()
        return OuterReply(403)

    platform.on("libraries", "POST", DOCUMENTS, slow_receipt)
    platform.intercept(answer)
    error = await refused(sdk.libraries.upload(LIBRARY, [text_file("arrives", "1.txt"), text_file("no", "2.txt")]))
    assert error.filename == "2.txt"
    [document] = libraries.documents
    assert error.completed_receipts == (
        LibraryDocumentReceipt(document_id=document.document_id, library_id=LIBRARY, filename="1.txt"),
    )


async def test_after_a_failure_no_other_file_leaves(platform: Platform, libraries: Libraries, sdk: DualeAISDK) -> None:
    detail = "Document upload exceeds 524288000 byte limit"
    refusal = Reply(413, problem(413, "DOCUMENT_UPLOAD_TOO_LARGE", detail))
    platform.on("libraries", "POST", UPLOADS, lambda _: refusal)
    names = [f"film-{number}.mov" for number in range(20)]
    error = await refused(sdk.libraries.upload(LIBRARY, [text_file("a", name) for name in names]))
    # The first files leave together, and any of them can be the first that is refused.
    assert error.filename in names
    assert str(error).startswith(f'"{error.filename}": ')
    assert detail in str(error)
    assert error.code == "DOCUMENT_UPLOAD_TOO_LARGE"
    assert libraries.uploads < len(names)


async def test_a_call_that_fails_before_a_file_leaves_names_the_task(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    platform.on("libraries", "POST", ROOT, lambda _: CUT)
    with pytest.raises(DualeAIConnectionError) as lost:
        await attach(sdk, platform, [text_file("a")])
    assert (lost.value.task_id, lost.value.retryable) == (TASK, True)


async def test_a_refused_permission_stays_an_error_of_access(
    platform: Platform, libraries: Libraries, sdk: DualeAISDK
) -> None:
    refusal = Reply(403, problem(403, "AUTHORIZATION_FAILED", "library:upload is missing"))
    platform.on("libraries", "POST", UPLOADS, lambda _: refusal)
    with pytest.raises(DualeAIAuthError, match="library:upload is missing"):
        await sdk.libraries.upload(LIBRARY, [text_file("a")])


@pytest.mark.parametrize("moment", ["travels", "is read"])
async def test_a_cancelled_call_or_the_end_of_the_sdk_stops_a_file(
    platform: Platform, libraries: Libraries, moment: str
) -> None:
    reached = asyncio.Event()

    async def never(one: OuterRequest) -> OuterAnswer:
        if one.method == "PUT":
            reached.set()
            await asyncio.Event().wait()
        return None

    if moment == "travels":
        platform.intercept(never)
    else:
        libraries.look = lambda _: reached.set()
    files = [FileData(random.randbytes(9 * libraries.part_bytes), "a.bin")]
    async with sdk_on(platform, replace(WAITS, document_poll=timedelta(minutes=8))) as sdk:
        given_up = asyncio.create_task(attach(sdk, platform, files))
        await reached.wait()
        given_up.cancel("the visitor left")
        with pytest.raises(asyncio.CancelledError, match="the visitor left"):
            await given_up

        reached.clear()
        closed = asyncio.create_task(attach(sdk, platform, files))
        await reached.wait()
        async with asyncio.timeout(10):
            await sdk.close()
            with pytest.raises(DualeAIConnectionError if moment == "is read" else LibraryUploadError, match="closed"):
                await closed
    assert not platform.bodies(TASKS)
