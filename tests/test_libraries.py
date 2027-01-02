"""`sdk.libraries`: one request for each call, and what is refused before it leaves."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from dualeai import (
    BusinessError,
    DualeAISDK,
    FileData,
    LibrariesClient,
    Library,
    LibraryDocument,
    LibraryDocumentFailure,
    LibraryDocumentPage,
    LibraryDocumentReceipt,
)
from dualeai.attachments import poll
from dualeai.context import TIMING
from tests.support.libraries import DOCUMENTS, LIBRARY, ROOT, Libraries
from tests.support.platform import CUT, Answer, Platform, Received, Reply, problem
from tests.support.shared import QUICK, sdk_on

DOCUMENT = "376dbee0-d70a-52e4-a801-d9dd72a5a083"
ONE = f"{ROOT}/{LIBRARY}"
ONE_DOCUMENT = f"{DOCUMENTS}/{DOCUMENT}"

TAGS: dict[str, str | int | float | bool] = {
    "customer_ref": "A-1",
    "camelCase": True,
    "With Spaces": 2.5,
    "created_at": "mine",
    "units": 12,
}
"""The names of the customer, in every form that a tool could be tempted to change."""

LIBRARY_SENT: dict[str, object] = {
    "id": LIBRARY,
    "path": "contracts/2026",
    "tags": TAGS,
    "updated_by": "service_account:stock-desk",
    "updated_at": "2026-12-27T20:00:00.123456Z",
    "created_at": "2026-12-01T08:30:00+01:00",
    "deleted_at": None,
}
LIBRARY_READ = Library(
    id=LIBRARY,
    path="contracts/2026",
    tags=TAGS,
    updated_by="service_account:stock-desk",
    updated_at=datetime(2026, 12, 27, 20, 0, 0, 123456, tzinfo=UTC),
    created_at=datetime(2026, 12, 1, 8, 30, tzinfo=timezone(timedelta(hours=1))),
)
DOCUMENT_SENT: dict[str, object] = {
    "document_id": DOCUMENT,
    "library_id": LIBRARY,
    "filename": "scan.pdf",
    "description": None,
    "content_type": "application/pdf",
    "size_bytes": 1200,
    "page_count": 3,
    "created_at": "2026-12-27T20:00:00Z",
    "deleted_at": None,
    "status": "ready",
    "progress_pct": 100,
    "failure": None,
    "tags": TAGS,
}
DOCUMENT_READ = LibraryDocument(
    document_id=DOCUMENT,
    library_id=LIBRARY,
    filename="scan.pdf",
    description=None,
    content_type="application/pdf",
    size_bytes=1200,
    page_count=3,
    status="ready",
    progress_pct=100,
    failure=None,
    tags=TAGS,
    created_at=datetime(2026, 12, 27, 20, tzinfo=UTC),
)


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    async with sdk_on(platform, replace(QUICK, document_poll=timedelta(milliseconds=8))) as one:
        yield one


def requests(platform: Platform) -> list[tuple[str, str, object]]:
    return [(one.method, one.path, one.body) for one in platform.received]


async def test_each_method_on_a_library_takes_plain_arguments_and_sends_one_request(
    platform: Platform, sdk: DualeAISDK
) -> None:
    platform.on("libraries", "POST", ROOT, lambda _: Reply(201, LIBRARY_SENT))
    platform.on("libraries", "GET", ROOT, lambda _: Reply(200, {"libraries": [LIBRARY_SENT]}))
    platform.on("libraries", "GET", ONE, lambda _: Reply(200, LIBRARY_SENT))
    platform.on("libraries", "PATCH", ONE, lambda _: Reply(200, LIBRARY_SENT))
    platform.on("libraries", "DELETE", ONE, lambda _: Reply(204))

    assert await sdk.libraries.create("contracts/2026") == LIBRARY_READ
    assert await sdk.libraries.list() == (LIBRARY_READ,)
    assert await sdk.libraries.get(LIBRARY) == LIBRARY_READ
    assert await sdk.libraries.update(LIBRARY, path="contracts/2027") == LIBRARY_READ
    assert await sdk.libraries.update(LIBRARY, tags=TAGS) == LIBRARY_READ
    assert await sdk.libraries.update(LIBRARY, path="contracts/2027", tags={}) == LIBRARY_READ
    assert await sdk.libraries.delete(LIBRARY) is None
    assert requests(platform) == [
        ("POST", ROOT, {"path": "contracts/2026"}),
        ("GET", ROOT, None),
        ("GET", ONE, None),
        ("PATCH", ONE, {"path": "contracts/2027"}),
        ("PATCH", ONE, {"tags": TAGS}),
        ("PATCH", ONE, {"path": "contracts/2027", "tags": {}}),
        ("DELETE", ONE, None),
    ]


async def test_each_method_on_a_document_takes_plain_arguments_and_sends_one_request(
    platform: Platform, sdk: DualeAISDK
) -> None:
    cursor = "a+b/c=&d e"
    listed = Reply(200, {"documents": [DOCUMENT_SENT], "next_cursor": cursor})
    platform.on("libraries", "GET", DOCUMENTS, lambda _: listed)
    platform.on("libraries", "GET", ONE_DOCUMENT, lambda _: Reply(200, DOCUMENT_SENT))
    platform.on("libraries", "DELETE", ONE_DOCUMENT, lambda _: Reply(204))

    page = LibraryDocumentPage(documents=(DOCUMENT_READ,), next_cursor=cursor)
    assert await sdk.libraries.list_documents(LIBRARY) == page
    assert await sdk.libraries.list_documents(LIBRARY, limit=20, cursor=page.next_cursor) == page
    assert await sdk.libraries.list_documents(LIBRARY, cursor=None) == page
    for limit in (1, 500):
        assert await sdk.libraries.list_documents(LIBRARY, limit=limit) == page
    assert await sdk.libraries.get_document(LIBRARY, DOCUMENT) == DOCUMENT_READ
    assert await sdk.libraries.delete_document(LIBRARY, DOCUMENT) is None

    first, second, third, least, most, *others = requests(platform)
    assert first == third == ("GET", DOCUMENTS, None)
    assert (second[0], urlsplit(second[1]).path) == ("GET", DOCUMENTS)
    assert parse_qs(urlsplit(second[1]).query) == {"limit": ["20"], "cursor": [cursor]}
    assert [least, most] == [("GET", f"{DOCUMENTS}?limit={limit}", None) for limit in (1, 500)]
    assert others == [("GET", ONE_DOCUMENT, None), ("DELETE", ONE_DOCUMENT, None)]


async def test_a_document_says_why_it_failed_also_with_the_words_of_a_later_version(
    platform: Platform, sdk: DualeAISDK
) -> None:
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    for code, status in (("ENCRYPTED_DOCUMENT", "failed"), ("A_NEW_CODE", "a_new_status")):
        failure = problem(422, code, "It is protected by a password.", retryable=False, request_id=None)
        sent = {**DOCUMENT_SENT, "status": status, "failure": {**failure, "trace_id": trace_id}}
        platform.on("libraries", "GET", ONE_DOCUMENT, lambda _, sent=sent: Reply(200, sent))
        document = await sdk.libraries.get_document(LIBRARY, DOCUMENT)
        assert document.failure == LibraryDocumentFailure(
            code=code,
            title="Refused",
            detail="It is protected by a password.",
            retryable=False,
            trace_id=trace_id,
        )
        # A document that is saved or printed shows the words of Duale AI, and nothing of this package.
        assert (repr(document.status), repr(document.failure.code)) == (repr(status), repr(code))


async def test_what_a_method_gives_cannot_be_changed_and_skips_what_a_later_version_adds(
    platform: Platform, sdk: DualeAISDK
) -> None:
    later = {**LIBRARY_SENT, "owner": {"name": "a"}}
    platform.on("libraries", "GET", ROOT, lambda _: Reply(200, {"libraries": [later], "total": 1}))
    [library] = await sdk.libraries.list()
    assert library == LIBRARY_READ
    with pytest.raises(FrozenInstanceError):
        library.path = "mine"  # ty: ignore[invalid-assignment] -- the fault itself


async def test_a_lost_request_is_sent_again(platform: Platform, sdk: DualeAISDK) -> None:
    answers: list[Answer] = [CUT, Reply(503), Reply(201, LIBRARY_SENT)]
    platform.on("libraries", "POST", ROOT, lambda _: answers.pop(0))
    assert await sdk.libraries.create("contracts/2026") == LIBRARY_READ
    assert requests(platform) == [("POST", ROOT, {"path": "contracts/2026"})] * 3


async def test_a_refusal_says_why(platform: Platform, sdk: DualeAISDK) -> None:
    refusal = Reply(404, problem(404, "NOT_FOUND", "Library not found"))
    platform.on("libraries", "GET", ONE, lambda _: refusal)
    with pytest.raises(BusinessError, match="Library not found") as wrong:
        await sdk.libraries.get(LIBRARY)
    assert (wrong.value.code, wrong.value.task_id) == ("NOT_FOUND", None)


# Waiting for a document


@pytest.mark.parametrize("last", ["ready", "failed"])
async def test_wait_for_document_reads_until_the_document_is_ready_or_failed(
    platform: Platform, sdk: DualeAISDK, last: str
) -> None:
    statuses = ["queued", "queued", "processing", "a_word_of_a_later_version", last, "read too often"]
    platform.on("libraries", "GET", ONE_DOCUMENT, lambda _: Reply(200, {**DOCUMENT_SENT, "status": statuses.pop(0)}))
    document = await sdk.libraries.wait_for_document(LIBRARY, DOCUMENT)
    assert document.status == last
    assert statuses == ["read too often"]


class Clock:
    """A time that passes only in the waits, so that a busy computer makes none late."""

    timing = TIMING

    def __init__(self) -> None:
        self.loop, self.waits = self, list[float]()

    def time(self) -> float:
        return sum(self.waits)

    async def pause(self, delay: timedelta) -> None:
        self.waits.append(delay.total_seconds())


@pytest.mark.parametrize("reading", [3, 30, 600])
async def test_a_wait_ends_soon_after_the_document_is_ready_without_many_reads(reading: int) -> None:
    clock = Clock()

    async def ready() -> bool | None:
        return clock.time() >= reading or None

    await poll(clock, ready)  # ty: ignore[invalid-argument-type] -- the clock has all that the wait uses
    assert clock.time() - reading < max(1, reading / 4)
    assert max(clock.waits) <= TIMING.document_poll.total_seconds()
    assert len(clock.waits) < 20 + reading / 5


async def test_only_the_caller_limits_the_wait_for_a_document(platform: Platform, sdk: DualeAISDK) -> None:
    async with asyncio.timeout(10):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(None) as limit:

                def late_at_the_fifth(_: Received) -> Reply:
                    if len(platform.received) == 5:
                        limit.reschedule(asyncio.get_running_loop().time())
                    return Reply(200, {**DOCUMENT_SENT, "status": "processing"})

                platform.on("libraries", "GET", ONE_DOCUMENT, late_at_the_fifth)
                await sdk.libraries.wait_for_document(LIBRARY, DOCUMENT)
    assert limit.expired()


# Sending files


async def test_upload_gives_a_receipt_for_each_file_in_their_order_and_adds_no_tag(
    platform: Platform, sdk: DualeAISDK
) -> None:
    libraries = Libraries(platform)
    others = asyncio.Event()

    async def add(request: Received) -> Reply:
        body = request.body
        assert isinstance(body, dict)
        assert "tags" not in body
        # The first file is the last one to arrive.
        if body["filename"] == "b.txt":
            await others.wait()
        receipt = libraries.add(request)
        if len(libraries.documents) == 2:
            others.set()
        return receipt

    platform.on("libraries", "POST", DOCUMENTS, add)
    names = ["b.txt", "a.txt", "c.txt"]
    files = [FileData(name.encode(), name, f"The file {name}") for name in names]
    async with asyncio.timeout(10):
        receipts = await sdk.libraries.upload(LIBRARY, files=files)
    ids = {one.filename: one.document_id for one in libraries.documents}
    assert receipts == tuple(
        LibraryDocumentReceipt(document_id=ids[name], library_id=LIBRARY, filename=name) for name in names
    )
    assert {one.filename: (one.content, one.description) for one in libraries.documents} == {
        name: (name.encode(), f"The file {name}") for name in names
    }
    assert not libraries.paths


async def test_a_file_sent_again_to_a_library_is_a_second_document(platform: Platform, sdk: DualeAISDK) -> None:
    libraries = Libraries(platform)
    for _ in range(2):
        await sdk.libraries.upload(LIBRARY, [FileData(b"a", "a.txt")])
    assert [one.filename for one in libraries.documents] == ["a.txt", "a.txt"]


# What is refused before any request


@pytest.mark.parametrize(
    ("call", "kind", "says"),
    [
        (lambda own: own.create(""), ValueError, '"path" is refused: String should have at least 1 character.'),
        (
            lambda own: own.create("agent/{private}"),
            ValueError,
            '"path" is refused: it cannot hold any of the characters {}*.',
        ),
        (lambda own: own.create(None), TypeError, '"path" is refused: Input should be a valid string.'),
        (lambda own: own.create(path="a", tag="b"), TypeError, "unexpected keyword argument 'tag'"),
        (lambda own: own.update(LIBRARY), TypeError, 'libraries.update() needs a "path" or "tags" to change.'),
        (lambda own: own.update(LIBRARY, tags="private"), TypeError, '"tags" is refused: Input should be a valid dict'),
        (lambda own: own.update(LIBRARY, tags=["ab"]), TypeError, '"tags" is refused: Input should be a valid dict'),
        (lambda own: own.update(LIBRARY, tags={"private": None}), TypeError, '"tags" is refused: '),
        (
            lambda own: own.update(LIBRARY, tags={"private": 2**60}),
            ValueError,
            '"tags" is refused: Input should be less',
        ),
        (lambda own: own.list_documents(LIBRARY, next="a"), TypeError, "unexpected keyword argument 'next'"),
        (lambda own: own.list_documents(LIBRARY, limit=0), ValueError, '"limit" is refused: Input should be greater'),
        (lambda own: own.list_documents(LIBRARY, limit=501), ValueError, '"limit" is refused: Input should be less'),
        (lambda own: own.list_documents(LIBRARY, limit="private"), TypeError, '"limit" is refused: Input should be a'),
        (lambda own: own.list_documents(LIBRARY, cursor=""), ValueError, '"cursor" is refused: String should have at'),
        (lambda own: own.wait_for_document(LIBRARY, DOCUMENT, timeout=3), TypeError, "argument 'timeout'"),
    ],
)
async def test_what_cannot_be_right_is_refused_before_any_request_and_never_quoted(
    platform: Platform,
    sdk: DualeAISDK,
    call: Callable[[LibrariesClient], Awaitable[object]],
    kind: type[Exception],
    says: str,
) -> None:
    with pytest.raises(kind) as wrong:
        await call(sdk.libraries)
    assert says in str(wrong.value)
    assert "private" not in str(wrong.value)
    assert not platform.outer


@pytest.mark.parametrize(
    "wrong",
    [
        "",
        ".",
        "..",
        "../../../hpke/stop",
        "contracts/2026",
        "contracts.2026",
        "contracts?all=1",
        "contracts#all",
        "%2e%2e%2f%2e%2e%2f",
        "too-short",
        "x" * 129,
        f"{LIBRARY}\n",
        "contrats-été-2026",
        None,
        LIBRARY.encode(),
    ],
)
async def test_an_id_that_could_name_something_else_in_the_address_is_refused_before_any_request(
    platform: Platform, sdk: DualeAISDK, wrong: str
) -> None:
    own = sdk.libraries
    calls: list[Callable[[], Awaitable[object]]] = [
        lambda: own.get(wrong),
        lambda: own.update(wrong, tags={}),
        lambda: own.delete(wrong),
        lambda: own.upload(wrong, [FileData(b"a", "a.txt")]),
        lambda: own.list_documents(wrong),
        lambda: own.get_document(wrong, DOCUMENT),
        lambda: own.get_document(LIBRARY, wrong),
        lambda: own.wait_for_document(wrong, DOCUMENT),
        lambda: own.wait_for_document(LIBRARY, wrong),
        lambda: own.delete_document(wrong, DOCUMENT),
        lambda: own.delete_document(LIBRARY, wrong),
    ]
    for call in calls:
        with pytest.raises(ValueError if isinstance(wrong, str) else TypeError) as error:
            await call()
        assert str(error.value).startswith("This is not the ID of a Library or of a document, as create(), list()")
    assert not platform.outer
