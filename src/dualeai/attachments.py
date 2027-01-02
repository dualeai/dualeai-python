"""The files of a Task or of a Library: they are opened, sent in parts, and waited for."""

import asyncio
import hashlib
import inspect
import io
import json
import os
import re
import stat
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import timedelta
from errno import errorcode
from functools import partial
from http import HTTPStatus
from os import PathLike
from typing import IO, Final, TypeAlias, TypeGuard
from urllib.parse import quote
from weakref import WeakValueDictionary

from pydantic import BaseModel, SecretStr, create_model
from typing_extensions import TypeVar

from dualeai._failures import answer_error, problem_of
from dualeai._wire import checked_request, read_wire_model
from dualeai.context import Context, Limit
from dualeai.events.client import Progress, attempt, call
from dualeai.events.transport import Method, OutgoingRequest, Target
from dualeai.exceptions import BusinessError, DualeAIAuthError, DualeAIError, LibraryUploadError
from dualeai.models.attachment import Attachment
from dualeai.models.library import (
    LibraryCreateRequest,
    LibraryDocumentCreatePartRef,
    LibraryDocumentCreateRequest,
    LibraryDocumentCreateResponse,
    LibraryDocumentListRequest,
    LibraryDocumentPage,
    LibraryDocumentUploadRequest,
    LibraryDocumentUploadResponse,
    LibraryResponseDocumentStatus,
    LibraryWithRevision,
    PublicIndexedDocument,
)
from dualeai.models.library import LibraryDocumentFailure as WireDocumentFailure
from dualeai.types import ErrorCode, FileData, FileInput, LibraryDocumentReceipt

T = TypeVar("T")

_AT_ONCE: Final = 12
"""How many files of one call are sent at once. More than the parts that travel at once: a small file waits for the
answers of Duale AI most of its time."""
_LISTED_AT_ONCE: Final[int] = LibraryDocumentListRequest.model_json_schema()["properties"]["limit"]["maximum"]
"""The most documents that Duale AI puts on one page of a list. Each page waits for the one before, so a few large ones
come sooner."""
_HASH_TAG: Final = "sha256"
"""The tag that `ask()` puts on a document: the SHA-256 of its bytes. The same request, sent again, finds it."""
_HASHED_AT_ONCE: Final = 1024 * 1024
_SENT_AT_ONCE: Final = 256 * 1024
"""How much of a part is in memory. The storage has the time of one silence to take it: a slow line needs it small."""
_Words: Final = create_model(  # ty: ignore[no-matching-overload] -- types that exist only at run time
    "_Words",
    **{
        name: (field.annotation, field)
        for name, field in LibraryDocumentCreateRequest.model_fields.items()
        if name in ("filename", "description")
    },
)
"""What the Agent reads of a file. Checked before anything leaves: Duale AI reads these words after the file."""
_TURNS: Final[WeakValueDictionary[int, threading.Lock]] = WeakValueDictionary()
"""One for each open file, by its `id()`: its parts, and the calls that were given the same one, share one position."""
_PASSING: Final = (b"RequestTimeout", b"IncompleteBody", b"ClientDisconnect")
"""The words of the storage for a part that did not arrive whole, under the status of a wrong request."""


@dataclass(frozen=True)
class _Data:
    """The bytes of one file, read piece by piece: once for their hash, then again when they leave."""

    source: "_Source"
    version: tuple[int, int] | None
    size: int
    turn: threading.Lock

    def read(self, offset: int, size: int) -> bytes:
        """Give one piece, or see that the file is no longer the one that was measured."""
        with self.turn, _opened(self.source) as file:
            file.seek(offset)
            piece = file.read(size)
            if len(piece) != size or _version_of(file) != self.version:
                raise DualeAIError("the file changed while it was read. Send it again once nothing writes to it.")
            return piece


@dataclass(frozen=True)
class _File:
    """One file, hashed."""

    filename: str
    description: str | None
    data: _Data
    hash: str
    """Its SHA-256."""


@dataclass(frozen=True)
class _Part:
    """Where one part of a file goes."""

    number: int
    url: SecretStr
    """Whoever has this address can write the file."""
    offset: int
    length: int


@dataclass(frozen=True)
class _Upload:
    id: str
    parts: tuple[_Part, ...]


@dataclass(frozen=True)
class _Destination:
    """Where the files of one call go."""

    context: Context
    library_id: str
    task_id: str | None
    """`None` for files that belong to no Task."""


async def attach_files(context: Context, task_id: str, files: Sequence[FileInput], *, is_new: bool) -> list[Attachment]:
    """Send the files of a Task to the Library of that Task, wait until Duale AI has read them all, and name them.

    A file that this Library already holds is not sent again. `is_new` says that the SDK has just made this Task ID: its
    Library holds nothing.
    """
    opened = await _open_files(files, task_id)
    if not opened:
        return []

    def request(target: Target) -> OutgoingRequest:
        body = LibraryCreateRequest(path=f"agent/{target.agent_id}/task/{task_id}")
        return OutgoingRequest("POST", _path_of(target, []), body.model_dump_json().encode(), None)

    library = await call(
        context,
        "libraries",
        request,
        read=lambda data: read_wire_model(LibraryWithRevision, data, "a Library"),
        task_id=task_id,
    )
    to = _Destination(context, str(library.id), task_id)
    receipts = await _send_each(opened, [] if is_new else await _documents_of(to), to)

    async def all_read() -> bool | None:
        documents = {str(document.document_id): document for document in await _documents_of(to)}
        for receipt in receipts:
            failure = _failure_of(documents.get(receipt.document_id))
            if failure is not None:
                raise _upload_error(failure, receipt.filename, [one for one in receipts if one != receipt], task_id)
        ready = LibraryResponseDocumentStatus.ready
        return True if all(documents[one.document_id].status == ready for one in receipts) else None

    await poll(context, all_read)
    return [
        # A Task that continues another keeps one attachment for each key, so no two Tasks may use the same key.
        Attachment(key=receipt.document_id, filename=file.filename, description=file.description or "")
        for receipt, file in zip(receipts, opened, strict=True)
    ]


async def upload_files(
    context: Context, library_id: str, files: Sequence[FileInput]
) -> tuple[LibraryDocumentReceipt, ...]:
    """Send the files to a Library and give a receipt for each, in the same order."""
    return tuple(await _send_each(await _open_files(files, None), [], _Destination(context, library_id, None)))


async def library_call(
    context: Context,
    method: Method,
    path: Sequence[str],
    body: BaseModel | None,
    *,
    read: Callable[[bytes], T],
    task_id: str | None,
) -> T:
    """Send one request about the Libraries. A second one changes nothing, so a lost one is sent again."""
    written = None if body is None else body.model_dump_json(by_alias=True, exclude_unset=True).encode()
    return await call(
        context,
        "libraries",
        lambda target: OutgoingRequest(method, _path_of(target, path), written, None),
        read=read,
        task_id=task_id,
    )


def _path_of(target: Target, path: Sequence[str]) -> str:
    return "/".join(["/v1/hpke/tenants", target.tenant_id, *path])


async def poll(context: Context, read: Callable[[], Awaitable[T | None]]) -> T:
    """Read until `read` gives an answer.

    Each wait is a quarter of the time so far, so the end is known soon, whether Duale AI reads a file in seconds or in
    minutes. It is never less than an eighth of `document_poll`, nor more than all of it.
    """
    longest, began = context.timing.document_poll, context.loop.time()
    while True:
        answer = await read()
        if answer is not None:
            return answer
        so_far = timedelta(seconds=context.loop.time() - began)
        await context.pause(min(max(so_far / 4, longest / 8), longest))


async def _documents_of(to: _Destination) -> list[PublicIndexedDocument]:
    """Give every document of the Library."""
    documents: list[PublicIndexedDocument] = []
    query = f"?limit={_LISTED_AT_ONCE}"
    while True:
        page = await library_call(
            to.context,
            "GET",
            [to.library_id, f"documents{query}"],
            None,
            read=lambda data: read_wire_model(LibraryDocumentPage, data, "the documents of a Library"),
            task_id=to.task_id,
        )
        documents += page.documents
        if page.next_cursor is None:
            return documents
        query = f"?limit={_LISTED_AT_ONCE}&cursor={quote(page.next_cursor, safe='')}"


def _failure_of(document: PublicIndexedDocument | None) -> DualeAIError | None:
    if document is None:
        return DualeAIError("the document was deleted before Duale AI had read it.", retryable=True)
    if document.failure is None:
        return None
    return _document_error(document.failure)


def _document_error(failure: WireDocumentFailure) -> DualeAIError:
    error = answer_error(failure.status, problem_of(failure.model_dump_json().encode()))
    # Its `detail` says why Duale AI cannot read the file, and what to change.
    error.args = (failure.detail,)
    return error


# What the developer gives


_Source: TypeAlias = PathLike[str] | IO[bytes]


def _opened(source: _Source) -> AbstractContextManager[IO[bytes]]:
    # A path is opened again for each piece: many files can wait for their turn, and the system lets a process open few.
    return open(source, "rb") if isinstance(source, PathLike) else nullcontext(source)


_TAKES_OPEN: Final = 'open it with "rb", or give the "file" of an upload.'


def _version_of(file: IO[bytes]) -> tuple[int, int] | None:
    """Tell one state of a file of the disk from the next one. `None` for data in memory."""
    if not isinstance(file, io.BufferedReader):
        return None
    facts = os.fstat(file.fileno())
    return facts.st_size, facts.st_mtime_ns


async def _from_disk(read: Callable[[], T]) -> T:
    """Read in a thread. The error of the disk quotes the whole path, so only its word is kept."""
    try:
        return await asyncio.to_thread(read)
    except (OSError, ValueError) as error:
        number = error.errno if isinstance(error, OSError) else None
    if number is None:
        raise DualeAIError(
            'the file cannot be read. Open it with "rb", give it before you close it, and give a pipe as its bytes.'
        )
    word = errorcode.get(number, number)
    raise DualeAIError(
        f"the file cannot be read ({word}). Check its path, its permissions, and that nothing writes to it."
    )


async def _open_files(files: Sequence[FileInput], task_id: str | None) -> list[_File]:
    """Read every file before the first request, so that a wrong one sends nothing."""
    if not isinstance(files, Sequence) or isinstance(files, str | bytes):
        raise TypeError('"files" takes a list, such as [Path("report.pdf")].')
    named = [_named(one, f"files[{index}]") for index, one in enumerate(files)]
    opened: list[_File] = []
    for filename, description, source in named:
        try:
            turn = _TURNS.setdefault(id(source), threading.Lock())
            data = await _from_disk(partial(_measured, source, turn))
            opened.append(_File(filename, description, data, await _hash_of(data)))
        except DualeAIError as error:
            failure = error
        else:
            continue
        raise _upload_error(failure, filename, [], task_id)
    return opened


def _measured(source: _Source, turn: threading.Lock) -> _Data:
    # Before it is opened: a pipe would wait for whoever writes to it.
    if isinstance(source, PathLike) and not stat.S_ISREG(os.stat(source).st_mode):
        raise DualeAIError("this is a folder or a device, not a file.")
    with turn, _opened(source) as file:
        size = file.seek(0, os.SEEK_END)
        if size == 0:
            raise DualeAIError("the file is empty.")
        return _Data(source, _version_of(file), size, turn)


async def _hash_of(data: _Data) -> str:
    sha256 = hashlib.sha256()

    def add(offset: int) -> None:
        sha256.update(data.read(offset, min(_HASHED_AT_ONCE, data.size - offset)))

    for offset in range(0, data.size, _HASHED_AT_ONCE):
        # A thread for each piece: nothing cancels a thread, and the process would wait for the end of a large file.
        await _from_disk(partial(add, offset))
    return sha256.hexdigest()


def _named(given: object, where: str) -> tuple[str, str | None, _Source]:
    """Say what each input is, or how to write it."""
    description: object = None
    if isinstance(given, tuple) and len(given) == 2 and isinstance(given[0], PathLike):  # noqa: PLR2004 -- a path and its description
        given, description = given
    if isinstance(given, FileData):
        source, filename, description = given.data, given.filename, given.description
        if not (isinstance(source, bytes) or _is_open(source)):
            raise TypeError(f"{where}.data is not bytes or an open file: {_TAKES_OPEN}")
    elif isinstance(given, PathLike):
        source = given
        filename = os.fspath(given)
    else:
        raise TypeError(
            f'{where} is not a file: give Path("…"), (Path("…"), "what it is"), or '
            'FileData(data=…, filename="…"). A text is not a path here: a name that a visitor typed must not read your '
            "disk."
        )
    # Its last part, whichever computer wrote it: a folder is never sent.
    parts = [part for part in re.split(r"[\\/]", filename) if part] if isinstance(filename, str) else []
    if not parts:
        raise TypeError(f"{where} has no filename.")
    words = {"filename": parts[-1], "description": description}
    checked_request(_Words, words, {name: f"{where}.{name}" for name in words})
    opened = io.BytesIO(source) if isinstance(source, bytes) else source
    return parts[-1], description if isinstance(description, str) else None, opened


def _is_open(source: object) -> TypeGuard[IO[bytes]]:
    read, seek = getattr(source, "read", None), getattr(source, "seek", None)
    # The upload of a web framework is not the file, which it holds: its `read()` must be awaited.
    if not callable(read) or not callable(seek) or inspect.iscoroutinefunction(read):
        return False
    try:
        # A file opened as text gives a `str`. This reads nothing, so a pipe does not wait.
        return isinstance(read(0), bytes)
    except (OSError, ValueError):
        # A closed file, for example: the error of its first reading names it.
        return True


# What leaves


async def _send_each(
    files: Sequence[_File], held: Sequence[PublicIndexedDocument], to: _Destination
) -> list[LibraryDocumentReceipt]:
    """Send each file that is not among the `held` documents. After a failure, no other file starts."""
    turns = asyncio.Semaphore(_AT_ONCE)
    failures: list[tuple[str, DualeAIError]] = []

    async def send(file: _File) -> LibraryDocumentReceipt | None:
        async with turns:
            if failures:
                return None
            try:
                document_id = _document_with(file, held) or await _send_file(file, to)
            except DualeAIError as error:
                failures.append((file.filename, error))
                return None
            return LibraryDocumentReceipt(document_id=document_id, library_id=to.library_id, filename=file.filename)

    arrived = [receipt for receipt in await _at_once(map(send, files)) if receipt is not None]
    if not failures:
        return arrived
    filename, error = failures[0]
    # A refused token or permission says nothing about one file: it stays the error that it is.
    raise error if isinstance(error, DualeAIAuthError) else _upload_error(error, filename, arrived, to.task_id)


def _document_with(file: _File, documents: Iterable[PublicIndexedDocument]) -> str | None:
    """Give the ID of the document of a Task that holds this file.

    One that failed for good counts too: the same bytes would fail again.
    """
    for one in documents:
        same = one.filename == file.filename and one.tags.get(_HASH_TAG) == file.hash
        if same and not (one.failure and one.failure.retryable):
            return str(one.document_id)
    return None


async def _send_file(file: _File, to: _Destination) -> str:
    """Send one file, then add it to the Library. Gives the ID of the document."""
    upload = await library_call(
        to.context,
        "POST",
        ["document-uploads"],
        LibraryDocumentUploadRequest(size_bytes=file.data.size),
        read=_read_upload,
        task_id=to.task_id,
    )
    parts = await _at_once(_send_part(part, file.data, to) for part in upload.parts)
    fields: dict[str, object] = {
        "upload_id": upload.id,
        "filename": file.filename,
        "content_sha256": file.hash,
        "size_bytes": file.data.size,
        "parts": parts,
    }
    if file.description is not None:
        fields["description"] = file.description
    if to.task_id is not None:
        fields["tags"] = {_HASH_TAG: file.hash}
    try:
        created = await library_call(
            to.context,
            "POST",
            [to.library_id, "documents"],
            checked_request(LibraryDocumentCreateRequest, fields, {}),
            read=lambda data: read_wire_model(LibraryDocumentCreateResponse, data, "the receipt of a file"),
            task_id=to.task_id,
        )
    except BusinessError as error:
        details = error.problem_details
        # Only the tag of a Task's file tells which document it is.
        if to.task_id is None or details is None or details.status != HTTPStatus.CONFLICT:
            raise
        refused = error
    else:
        return str(created.document_id)
    # When the answer was lost and Duale AI has read the file since, it refuses the second request: the file is there.
    document_id = _document_with(file, await _documents_of(to))
    if document_id is None:
        raise refused
    return document_id


def _read_upload(data: bytes) -> _Upload:
    answer = read_wire_model(LibraryDocumentUploadResponse, data, "where to send a file")
    return _Upload(
        id=str(answer.upload_id),
        parts=tuple(
            _Part(part.part_number, SecretStr(str(part.upload_url)), part.offset, part.length) for part in answer.parts
        ),
    )


async def _send_part(part: _Part, data: _Data, to: _Destination) -> LibraryDocumentCreatePartRef:
    """Send one part to the file storage, again when it is lost: a part that arrives twice is stored once."""
    context = to.context

    async def once(limit: Limit, _: Progress) -> str:
        limit.within(context.timing.silence)
        broken: DualeAIError | None = None

        async def pieces() -> AsyncIterator[bytes]:
            nonlocal broken
            end = part.offset + part.length
            for offset in range(part.offset, end, _SENT_AT_ONCE):
                try:
                    piece = await _from_disk(partial(data.read, offset, min(_SENT_AT_ONCE, end - offset)))
                except DualeAIError as error:
                    # The HTTP library would replace it with an error of its own.
                    broken = error
                    raise
                yield piece
                # The storage took it.
                limit.within(context.timing.silence)

        try:
            answer = await context.transport.put(part.url.get_secret_value(), part.length, pieces())
        except DualeAIError as error:
            failure = broken or error
        else:
            if not HTTPStatus.OK <= answer.status < HTTPStatus.MULTIPLE_CHOICES:
                failure = _storage_error(answer.status, answer.body)
            elif answer.etag:
                return answer.etag
            else:
                failure = DualeAIError(
                    'the file storage gave no "ETag" for a part. Check any proxy or firewall on the way.'
                )
        raise failure

    async with context.part_turns:
        etag = await attempt(context, once, task_id=to.task_id)
    return LibraryDocumentCreatePartRef(part_number=part.number, etag=etag)


def _storage_error(status: int, body: bytes) -> DualeAIError:
    crowded = status == HTTPStatus.TOO_MANY_REQUESTS
    passes = (
        crowded
        or status == HTTPStatus.REQUEST_TIMEOUT
        or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        or (status == HTTPStatus.BAD_REQUEST and any(b"<Code>" + word in body for word in _PASSING))
    )
    return DualeAIError(
        f"the file storage answered HTTP {status}.",
        code=ErrorCode.rate_limit_exceeded if crowded else None,
        retryable=passes,
    )


async def _at_once(works: Iterable[Coroutine[object, object, T]]) -> list[T]:
    """Do all of them at the same time. The first that fails ends the others, and its error is the one that leaves."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(work) for work in works]
    except* DualeAIError as errors:
        failure = errors.exceptions[0]
    else:
        return [task.result() for task in tasks]
    raise failure


def _upload_error(
    cause: DualeAIError, filename: str, arrived: Sequence[LibraryDocumentReceipt], task_id: str | None
) -> LibraryUploadError:
    """Give the public error of one file: what went wrong, after its name."""
    return LibraryUploadError(
        f"{json.dumps(filename, ensure_ascii=False)}: {cause}",
        filename=filename,
        completed_receipts=arrived,
        code=cause.code,
        retryable=cause.retryable,
        task_id=task_id,
        trace_id=cause.trace_id,
        problem_details=cause.problem_details,
    )
