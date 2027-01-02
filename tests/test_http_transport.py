"""What the SDK sends, over real TLS and real encryption."""

import asyncio
import gc
import re
import ssl
import time
import traceback
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import timedelta
from functools import partialmethod
from importlib.metadata import version
from pathlib import Path

import pytest
import trustme
from hpke_http.keys import generate_root_key_pair  # noqa: TID251 -- the roots of another installation
from hpke_http.middleware.aiohttp import HPKEEndpoint  # noqa: TID251 -- to make it wait less
from hpke_http.transport import RESPONSE_MEDIA_TYPE  # noqa: TID251 -- what an altered answer still names

from dualeai._platform_token import CREDENTIAL_TIMING, Credentials
from dualeai.config import Settings
from dualeai.events.http_transport import HttpTransport
from dualeai.events.transport import Method, OutgoingRequest, Transport
from dualeai.exceptions import (
    BusinessError,
    ConfigurationError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAIError,
)
from tests.support.certificate import server_context
from tests.support.libraries import ROOT as LIBRARIES
from tests.support.live_task import TASKS, settled, until
from tests.support.platform import (
    BRIDGE,
    CUT,
    EXCHANGE,
    HOSTS,
    WRONG_DATE,
    Fault,
    OuterReply,
    OuterRequest,
    Platform,
    Received,
    Reply,
    problem,
    refused,
    running_platform,
)
from tests.support.proxy import running_proxy
from tests.support.roots import roots_file
from tests.support.shared import QUICK, sdk_on

MEBIBYTE = 1024 * 1024
TWO_TRIES = replace(QUICK, attempts=2)
LIBRARIES_KEY = "/libraries/v1/hpke"
NEVER = timedelta(seconds=20)
"""A limit that a test does not expect to reach."""


@pytest.fixture
async def transport(platform: Platform) -> AsyncIterator[HttpTransport]:
    one = open_transport(platform.endpoint, platform.token)
    yield one
    await one.close()


def open_transport(endpoint: str, token: str) -> HttpTransport:
    """A transport that trusts the roots of the environment, as a client does."""
    config = Settings(token=token, agent_id=..., endpoint=endpoint, trusted_roots_file=...).read()
    credentials = Credentials(config.endpoint, config.token, CREDENTIAL_TIMING)
    return HttpTransport(config.endpoint, credentials, config.agent_id, config.roots, names_file=True)


async def send(to: Transport, path: str, *, method: Method = "GET", body: bytes | None = None) -> tuple[int, bytes]:
    async with to.send("http-bridge", lambda _: OutgoingRequest(method, path, body, None)) as answer:
        return answer.status, await answer.read()


async def failure_of(to: Transport, path: str = TASKS, *, body: bytes | None = None) -> DualeAIError:
    with pytest.raises(DualeAIError) as caught:
        await send(to, path, method="GET" if body is None else "POST", body=body)
    return caught.value


async def opens(to: HttpTransport) -> bool:
    """Open a WebSocket, then leave. False when nobody answers it, although the service does."""
    async with to.socket("http-bridge", lambda _: HOSTS, patience=NEVER, within=NEVER) as opened:
        return opened is not None


def sent(platform: Platform) -> dict[str, int]:
    return {
        "exchanges": platform.outer_count("POST", EXCHANGE),
        "keys": platform.outer_count("GET", BRIDGE),
        "requests": platform.outer_count("POST", BRIDGE),
        "sockets": platform.sockets,
    }


async def twenty(to: Transport) -> list[int]:
    return [status for status, _ in await asyncio.gather(*(send(to, f"{TASKS}/task-0001") for _ in range(20)))]


async def test_a_service_reads_the_request_and_its_answer_comes_back(platform: Platform, transport: Transport) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202, {"accepted": True}))
    body = '{"objective": "Compare the offers — été 🚚"}'.encode()
    assert await send(transport, f"{TASKS}?a=1", method="POST", body=body) == (202, b'{"accepted": true}')
    assert platform.received == [
        Received(
            service="http-bridge",
            method="POST",
            path=f"{TASKS}?a=1",
            headers={
                "user-agent": f"dualeai-python/{version('dualeai')}",
                "content-type": "application/json",
                "content-length": "50",  # in bytes, of the body before its encryption
            },
            body={"objective": "Compare the offers — été 🚚"},
            identity="service_account:stock-desk",
        )
    ]


async def test_a_stream_gives_its_events_as_they_come(platform: Platform, transport: Transport) -> None:
    first_was_read = asyncio.Event()

    async def events() -> AsyncIterator[str]:
        yield "id: 8:1\ndata: first\n\n"
        await first_was_read.wait()
        yield "id: 9:1\ndata: second\n\n"

    platform.on("http-bridge", "GET", f"{TASKS}/task-0001", lambda _: events())
    blocks = []
    request = OutgoingRequest("GET", f"{TASKS}/task-0001", None, "7:1")
    async with transport.send("http-bridge", lambda _: request) as answer:
        async for block in answer.iter_sse():
            blocks.append(block)
            first_was_read.set()
    assert blocks == [b"id: 8:1\ndata: first\n\n", b"id: 9:1\ndata: second\n\n"]
    assert platform.received[0].headers["last-event-id"] == "7:1"


async def test_on_the_way_a_request_shows_nothing_of_its_content(platform: Platform, transport: Transport) -> None:
    await send(transport, TASKS, method="POST", body=b'{"objective": "a secret plan"}')
    assert sent(platform) == {"exchanges": 1, "keys": 1, "requests": 1, "sockets": 0}
    for one in platform.outer:
        expected = f"Bearer {platform.token}" if one.path == EXCHANGE else None
        assert one.headers.get("Authorization") == expected
        assert not re.search(rb"a secret plan|/tasks|dualeai_", one.path.encode() + one.body)


async def test_the_first_call_asks_for_the_credential_and_the_key_at_the_same_time(
    platform: Platform, transport: Transport
) -> None:
    arrived: set[str] = set()
    both = asyncio.Event()

    async def neither_before_the_other(request: OuterRequest) -> None:
        arrived.add(request.path)
        if arrived == {EXCHANGE, BRIDGE}:
            both.set()
        await asyncio.wait_for(both.wait(), 10)

    platform.intercept(neither_before_the_other)
    assert (await send(transport, "/v1/hpke/none"))[0] == 404


async def test_every_call_succeeds_after_a_revocation_and_after_a_new_key_of_the_service(
    platform: Platform, transport: Transport, caplog: pytest.LogCaptureFixture
) -> None:
    platform.on("http-bridge", "GET", f"{TASKS}/task-0001", lambda _: Reply(200))
    assert await twenty(transport) == [200] * 20
    assert sent(platform) == {"exchanges": 1, "keys": 1, "requests": 20, "sockets": 0}
    platform.revoke()
    assert await twenty(transport) == [200] * 20
    assert sent(platform)["exchanges"] == 2
    platform.rotate_key()
    assert await twenty(transport) == [200] * 20
    assert len(platform.received) == 60, "a request that was read is not sent again"
    # What read the earlier key is closed, or Python says so when it finds it.
    gc.collect()
    assert "Unclosed" not in caplog.text


async def test_a_client_reads_no_key_that_another_one_has_unless_it_trusts_other_roots(
    platform: Platform, transport: Transport, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert (await send(transport, "/v1/hpke/none"))[0] == 404

    async def another() -> int:
        one = open_transport(platform.endpoint, platform.token)
        try:
            return (await send(one, "/v1/hpke/none"))[0]
        finally:
            await one.close()

    assert await another() == 404
    # A program can run each call in an event loop of its own.
    assert await asyncio.to_thread(asyncio.run, another()) == 404
    assert sent(platform) == {"exchanges": 1, "keys": 1, "requests": 3, "sockets": 0}

    monkeypatch.setenv("DUALEAI_TRUSTED_ROOTS_FILE", str(roots_file(tmp_path, generate_root_key_pair().public_key)))
    with pytest.raises(ConfigurationError, match="is signed by none of the roots in "):
        await another()
    assert sent(platform) == {"exchanges": 1, "keys": 2, "requests": 3, "sockets": 0}


async def test_a_new_key_of_the_service_reaches_every_client_and_no_late_one_brings_the_earlier_back(
    platform: Platform, transport: HttpTransport
) -> None:
    assert (await send(transport, "/v1/hpke/none"))[0] == 404
    second, third = (open_transport(platform.endpoint, platform.token) for _ in range(2))
    await second.prepare("http-bridge")
    platform.rotate_key()
    # Refused once, then sent again with the new key.
    assert (await send(second, "/v1/hpke/none"))[0] == 404
    assert sent(platform)["requests"] == 3
    # The first client still has the earlier key.
    await transport.prepare("http-bridge")
    assert (await send(third, "/v1/hpke/none"))[0] == 404
    assert sent(platform)["requests"] == 4
    assert (await send(transport, "/v1/hpke/none"))[0] == 404
    await second.close()
    await third.close()


async def test_the_services_the_storage_and_the_next_key_all_use_one_connection(
    platform: Platform, transport: HttpTransport
) -> None:
    async def piece() -> AsyncIterator[bytes]:
        yield b"abc"

    for _ in range(2):
        assert (await send(transport, "/v1/hpke/none"))[0] == 404
        async with transport.send("libraries", lambda _: OutgoingRequest("GET", "/v1/none", None, None)) as answer:
            assert answer.status == 404
        await transport.put(f"{platform.endpoint}/storage/part", 3, piece())
        platform.rotate_key()
    # The exchange leaves first, at the same time as a request.
    assert len({one.port for one in platform.outer if one.path != EXCHANGE}) == 1
    await until(lambda: platform.connections() == 1)


async def test_more_than_a_hundred_tasks_are_read_at_the_same_time(platform: Platform, transport: Transport) -> None:
    # aiohttp itself allows 100 connections.
    together, readers = asyncio.Event(), 0

    async def answer(_: Received) -> Reply:
        nonlocal readers
        readers += 1
        if readers == 101:
            together.set()
        await asyncio.wait_for(together.wait(), 10)
        return Reply(200)

    platform.on("http-bridge", "GET", f"{TASKS}/task-0001", answer)
    answers = await asyncio.gather(*(send(transport, f"{TASKS}/task-0001") for _ in range(101)))
    assert {status for status, _ in answers} == {200}


async def test_requests_and_a_websocket_use_one_key_and_ask_again_once_its_hour_is_over(
    platform: Platform, transport: HttpTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await opens(transport)
    assert (await send(transport, "/v1/hpke/none"))[0] == 404
    assert sent(platform) == {"exchanges": 1, "keys": 1, "requests": 1, "sockets": 1}
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() + 3600)
    assert await opens(transport)
    assert (await send(transport, "/v1/hpke/none"))[0] == 404
    assert sent(platform) == {"exchanges": 1, "keys": 2, "requests": 2, "sockets": 2}


async def test_the_service_reads_the_opening_of_a_websocket_as_a_request_and_the_way_sees_none_of_it(
    platform: Platform, transport: HttpTransport
) -> None:
    assert await opens(transport)
    assert (await send(transport, "/v1/hpke/none"))[0] == 404
    [opening], [request] = platform.openings, platform.received
    # The other header is the one that every WebSocket has.
    assert opening.headers.pop("sec-websocket-version") == "13"
    assert opening == replace(request, path=HOSTS)
    [outer] = [one for one in platform.outer if one.is_websocket]
    assert "Authorization" not in outer.headers
    assert not re.search(r"tool-hosts|dualeai", str((outer.path, outer.headers)))


@pytest.mark.parametrize("refuse", ["the credential", "the key", "both", "inside"])
async def test_a_websocket_renews_what_the_service_refuses_and_opens(
    platform: Platform, transport: HttpTransport, refuse: str
) -> None:
    assert (await send(transport, "/v1/hpke/none"))[0] == 404
    if refuse in ("the credential", "both"):
        platform.revoke()
    if refuse in ("the key", "both"):
        platform.rotate_key()
    if refuse == "inside":
        answers = [Reply(401), Reply(101)]
        platform.on("http-bridge", "GET", HOSTS, lambda _: answers.pop(0))
    assert await opens(transport)
    # Which one was refused, the encryption does not say.
    keys = 1 if refuse == "inside" else 2
    assert sent(platform) == {"exchanges": 2, "keys": keys, "requests": 1, "sockets": 2}


REFUSED = problem(403, "AUTHORIZATION_FAILED", "The caller lacks permission for this request.")
FULL = problem(
    503,
    "SERVICE_UNAVAILABLE",
    "No room is left",
    retry_after_seconds=7,
    trace_id="0af7651916cd43dd8448eb211c80319c",
)


@pytest.mark.parametrize(
    ("trouble", "kind", "says", "retryable"),
    [
        (
            lambda platform: platform.on("http-bridge", "GET", HOSTS, lambda _: Reply(403, REFUSED)),
            DualeAIAuthError,
            "Duale AI refused the token or a permission. The caller lacks permission for this request. "
            "(AUTHORIZATION_FAILED)",
            False,
        ),
        (
            lambda platform: platform.on("http-bridge", "GET", HOSTS, lambda _: Reply(503, FULL)),
            DualeAIConnectionError,
            "Duale AI could not answer. No room is left. Try again in 7 s. "
            "(SERVICE_UNAVAILABLE, trace ID 0af7651916cd43dd8448eb211c80319c)",
            True,
        ),
        (
            lambda platform: platform.on("http-bridge", "GET", HOSTS, lambda _: Reply(401)),
            DualeAIAuthError,
            "Duale AI refused the token or a permission. HTTP 401.",
            False,
        ),
        (
            lambda platform: setattr(platform, "faults", [Fault.ELSEWHERE]),
            DualeAIConnectionError,
            'The request was refused before Duale AI could read it (HTTP 421). Check "endpoint", and any proxy or '
            "firewall on the way.",
            False,
        ),
        (
            lambda platform: setattr(platform, "faults", [Fault.NO_STORE]),
            DualeAIConnectionError,
            "Duale AI could not answer. HTTP 503.",
            True,
        ),
    ],
    ids=["another organization", "no room", "no new credential helps", "another host", "no memory of what arrived"],
)
async def test_a_websocket_that_is_refused_inside_the_encryption_says_why(
    platform: Platform,
    transport: HttpTransport,
    *,
    trouble: Callable[[Platform], None],
    kind: type[DualeAIError],
    says: str,
    retryable: bool,
) -> None:
    trouble(platform)
    with pytest.raises(DualeAIError) as caught:
        await opens(transport)
    assert (type(caught.value), str(caught.value), caught.value.retryable) == (kind, says, retryable)


@pytest.mark.parametrize(
    "trouble",
    [
        lambda platform: setattr(platform, "faults", [Fault.NO_LOOKUP] * 2),
        lambda platform: platform.intercept(lambda one: platform.revoke() if one.path == BRIDGE else None),
        lambda platform: platform.intercept(lambda one: OuterReply(502) if one.path == EXCHANGE else None),
        lambda platform: platform.rotate_key(generate_root_key_pair()),
    ],
    ids=["no look at the credentials", "a credential that nobody knows", "no exchange", "a key of somebody else"],
)
async def test_a_websocket_that_does_not_open_says_what_an_ordinary_request_says(
    platform: Platform, trouble: Callable[[Platform], None]
) -> None:
    trouble(platform)
    said = []
    for is_websocket in (False, True):
        one = open_transport(platform.endpoint, platform.token_of(f"desk-{is_websocket}"))
        with pytest.raises(DualeAIError) as caught:
            await (opens(one) if is_websocket else send(one, HOSTS))
        await one.close()
        error = caught.value
        said.append((type(error), str(error), error.code, error.retryable, error.trace_id, error.problem_details))
    assert said[0] == said[1]


async def test_a_websocket_goes_on_when_the_credential_and_the_key_are_replaced(
    platform: Platform, transport: HttpTransport
) -> None:
    async with transport.socket("http-bridge", lambda _: HOSTS, patience=NEVER, within=NEVER) as opened:
        assert opened is not None
        socket, _ = opened
        platform.revoke()
        platform.rotate_key()
        assert (await send(transport, "/v1/hpke/none"))[0] == 404
        platform.tool_calls.links[0].write({"type": "after"})
        assert (await anext(socket)).data == '{"type": "after"}'
    assert platform.tool_calls.kinds == ["opened", "ended"]


async def test_closing_cuts_what_still_uses_a_key_that_was_replaced(platform: Platform) -> None:
    one = open_transport(platform.endpoint, platform.token)
    async with one.socket("http-bridge", lambda _: HOSTS, patience=NEVER, within=NEVER) as opened:
        assert opened is not None
        platform.rotate_key()
        assert (await send(one, "/v1/hpke/none"))[0] == 404
        await one.close()
        await until(lambda: platform.connections() == 0)


async def test_closing_leaves_no_connection_to_the_storage(platform: Platform) -> None:
    async def piece() -> AsyncIterator[bytes]:
        yield b"abc"

    one = open_transport(platform.endpoint, platform.token)
    await one.put(f"{platform.endpoint}/storage/part", 3, piece())
    assert platform.connections() == 1
    await one.close()
    await until(lambda: platform.connections() == 0)


async def test_a_close_that_is_cancelled_leaves_no_connection_and_nobody_who_waits(platform: Platform) -> None:
    async def never(_: OuterRequest) -> None:
        await asyncio.Event().wait()

    async def events() -> AsyncIterator[str]:
        yield "id: 1:1\ndata: first\n\n"
        await asyncio.Event().wait()

    platform.on("http-bridge", "GET", f"{TASKS}/task-0001", lambda _: events())
    one = open_transport(platform.endpoint, platform.token)

    async def read() -> None:
        async with one.send(
            "http-bridge", lambda _: OutgoingRequest("GET", f"{TASKS}/task-0001", None, None)
        ) as answer:
            async for _ in answer.iter_sse():
                pass

    stream = asyncio.create_task(read())
    await until(lambda: platform.open_streams == 1)
    async with one.socket("http-bridge", lambda _: HOSTS, patience=NEVER, within=NEVER) as opened:
        assert opened is not None
        platform.intercept(never)
        reading = asyncio.create_task(one.prepare("libraries"))
        await until(lambda: platform.outer_count("GET", LIBRARIES_KEY) == 1)
        assert platform.connections() == 3
        closing = asyncio.create_task(one.close())
        # It starts, then waits for what it ends.
        await asyncio.sleep(0)
        closing.cancel()
        assert isinstance(await settled(closing), asyncio.CancelledError)
        await until(lambda: platform.connections() == 0)
        await settled(reading)
        async with asyncio.timeout(10):
            assert isinstance(await settled(stream), DualeAIConnectionError)


async def test_an_open_stream_goes_on_when_the_credential_and_the_key_are_replaced(
    platform: Platform, transport: Transport
) -> None:
    replaced = asyncio.Event()

    async def events() -> AsyncIterator[str]:
        yield "data: before\n\n"
        await replaced.wait()
        yield "data: after\n\n"

    platform.on("http-bridge", "GET", f"{TASKS}/task-0001", lambda _: events())
    blocks = []
    request = OutgoingRequest("GET", f"{TASKS}/task-0001", None, None)
    async with transport.send("http-bridge", lambda _: request) as answer:
        async for block in answer.iter_sse():
            blocks.append(block)
            if not replaced.is_set():
                platform.revoke()
                platform.rotate_key()
                assert (await send(transport, "/v1/hpke/none"))[0] == 404
                replaced.set()
    assert blocks == [b"data: before\n\n", b"data: after\n\n"]


async def test_a_request_that_cannot_be_opened_twice_can_be_tried_later(
    platform: Platform, transport: Transport
) -> None:
    platform.intercept(lambda one: platform.revoke() if one.path == BRIDGE else None)
    error = await failure_of(transport)
    assert (type(error), error.retryable) == (DualeAIConnectionError, True)
    assert sent(platform)["requests"] == 2


async def test_a_401_of_the_service_gets_one_new_credential_for_every_call_that_was_refused(
    platform: Platform, transport: Transport
) -> None:
    seen: set[str] = set()

    def answer(request: Received) -> Reply:
        status = 200 if request.path in seen else 401
        seen.add(request.path)
        return Reply(status)

    platform.on("http-bridge", "GET", re.compile(r"^/v1/hpke/\d+$"), answer)
    answers = await asyncio.gather(*(send(transport, f"/v1/hpke/{number}") for number in range(20)))
    assert [status for status, _ in answers] == [200] * 20
    assert sent(platform) == {"exchanges": 2, "keys": 1, "requests": 40, "sockets": 0}


async def test_a_401_that_asks_for_a_stronger_sign_in_refuses_no_credential(
    platform: Platform, transport: Transport
) -> None:
    headers = {"www-authenticate": 'Bearer error="insufficient_user_authentication", acr_values="aal2"'}
    platform.on("http-bridge", "GET", "/v1/hpke/stronger", lambda _: Reply(401, headers=headers))
    assert (await send(transport, "/v1/hpke/stronger"))[0] == 401
    assert sent(platform) == {"exchanges": 1, "keys": 1, "requests": 1, "sockets": 0}


async def test_a_service_that_refuses_every_credential_does_not_start_an_exchange_for_each_call(
    platform: Platform, transport: Transport
) -> None:
    platform.on("http-bridge", "GET", "/v1/hpke/never", lambda _: Reply(401))
    assert [(await send(transport, "/v1/hpke/never"))[0] for _ in range(5)] == [401] * 5
    assert sent(platform)["exchanges"] == 2


async def test_a_service_token_revoked_while_it_is_used_ends_its_calls_with_the_words_of_duale_ai(
    platform: Platform, transport: Transport
) -> None:
    assert (await send(transport, "/v1/hpke/orders"))[0] == 404
    ended = problem(401, "AUTHENTICATION_FAILED", "The presented platform token is invalid or expired")
    platform.on("http-bridge", "GET", "/v1/hpke/orders", lambda _: Reply(401, ended))
    words = (
        "The service token ...k3Qz was revoked on 3 January 2027. "
        "An administrator can create a new one on the page of its account."
    )
    refusal = refused(401, "AUTHENTICATION_FAILED", words)
    platform.intercept(lambda one: refusal if one.path == EXCHANGE else None)
    error = await failure_of(transport, "/v1/hpke/orders")
    assert type(error) is DualeAIAuthError
    assert words in str(error)
    assert (error.code, error.retryable) == ("AUTHENTICATION_FAILED", False)


# The encryption accepts a clock from 30 s ahead of its own to 330 s behind it. The platform gives its time in whole
# seconds. After nine hours, the credential itself looks ended.
@pytest.mark.parametrize(
    ("ahead", "words"),
    [
        (timedelta(seconds=40), r"clock .* 4[01] s ahead"),
        (timedelta(seconds=-340), r"clock .* (339|340) s behind"),
        (timedelta(hours=9), r"clock .* s ahead"),
    ],
)
async def test_a_wrong_clock_is_named_and_nothing_is_sent_again(
    platform: Platform, ahead: timedelta, words: str
) -> None:
    platform.clock_skew(ahead)
    platform.on("libraries", "GET", LIBRARIES, lambda _: WRONG_DATE)
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIConnectionError, match=words) as caught:
            await sdk.libraries.list()
    assert not caught.value.retryable
    assert [one.path for one in platform.outer if one.path != EXCHANGE] == [LIBRARIES_KEY] * 2, "the key, one request"
    assert platform.outer_count("POST", EXCHANGE) == 1


# None of these clocks is refused by itself.
@pytest.mark.parametrize("ahead", [timedelta(0), timedelta(seconds=20), timedelta(seconds=-320)])
async def test_a_request_that_arrives_too_late_is_sent_again_and_no_clock_is_blamed(
    platform: Platform, ahead: timedelta
) -> None:
    answers = [WRONG_DATE] * (TWO_TRIES.attempts + 1) + [Reply(200, {"libraries": []})]
    platform.on("libraries", "GET", LIBRARIES, lambda _: answers.pop(0))
    platform.clock_skew(ahead)
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIConnectionError, match=r"^An encrypted request arrived too late") as caught:
            await sdk.libraries.list()
        assert caught.value.retryable
        assert await sdk.libraries.list() == ()
    assert answers == []


@pytest.mark.parametrize(
    ("fault", "words", "retryable"),
    [
        (Fault.TWICE, r"received a request twice", True),
        (Fault.ELSEWHERE, r'before Duale AI could read it \(HTTP 421\).*"endpoint"', False),
        (Fault.NO_STORE, r"could not answer.* HTTP 503", True),
    ],
)
async def test_a_request_that_the_encryption_refuses_once_opened_says_why(
    platform: Platform, *, fault: Fault, words: str, retryable: bool
) -> None:
    platform.on("libraries", "GET", LIBRARIES, lambda _: Reply(200, {"libraries": []}))
    tries = TWO_TRIES.attempts if retryable else 1
    platform.faults = [fault] * tries
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIConnectionError, match=words) as caught:
            await sdk.libraries.list()
        assert platform.outer_count("POST", LIBRARIES_KEY) == tries
        assert await sdk.libraries.list() == ()
    assert caught.value.retryable is retryable
    assert "clock" not in str(caught.value)


async def test_a_large_request_that_loses_its_end_on_the_way_is_sent_again_and_says_why(platform: Platform) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    platform.faults = [Fault.SHORTENED] * TWO_TRIES.attempts
    # The encryption seals one of up to 256 KiB whole, and then opens nothing of what is left of it.
    objective = "文" * 100_000
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIConnectionError, match=r"could not open an encrypted request") as caught:
            await sdk.ask(objective)
        assert platform.outer_count("POST", BRIDGE) == TWO_TRIES.attempts
        await sdk.ask(objective)
    assert caught.value.retryable


@pytest.mark.parametrize("step", [("POST", EXCHANGE), ("GET", BRIDGE), ("POST", BRIDGE)])
@pytest.mark.parametrize(
    ("status", "words", "retryable"),
    [
        (429, r"too many requests", True),
        (408, r"could not answer \(HTTP 408\)", True),
        (503, r"could not answer \(HTTP 503\)", True),
        (400, r"before Duale AI could read it \(HTTP 400\)", False),
        (403, r'before Duale AI could read it \(HTTP 403\).*"endpoint"', False),
        (302, r"before Duale AI could read it \(HTTP 302\)", False),
        (200, r'did not come from Duale AI.*"endpoint"', True),
    ],
)
async def test_an_answer_from_outside_the_encryption_says_who_answered(
    platform: Platform, transport: Transport, *, step: tuple[str, str], status: int, words: str, retryable: bool
) -> None:
    if (step, status) == (("POST", EXCHANGE), 200):
        words, retryable = r"before Duale AI could read it \(HTTP 200\)", False
    headers = {"Location": f"{platform.endpoint}/elsewhere", "Content-Type": "text/html"}
    blocked = OuterReply(status, b"<p>blocked</p>", headers)
    platform.intercept(lambda one: blocked if (one.method, one.path) == step else None)
    error = await failure_of(transport)
    assert type(error) is DualeAIConnectionError
    assert re.search(words, str(error))
    assert error.retryable is retryable
    assert error.code == ("RATE_LIMIT_EXCEEDED" if status == 429 else None)
    assert platform.outer_count("POST", "/elsewhere") + platform.outer_count("GET", "/elsewhere") == 0


async def test_a_gateway_that_refuses_the_request_of_the_key_refuses_no_credential(
    platform: Platform, transport: Transport
) -> None:
    platform.intercept(lambda one: OuterReply(422) if (one.method, one.path) == ("GET", BRIDGE) else None)
    error = await failure_of(transport)
    assert "before Duale AI could read it (HTTP 422)" in str(error)
    assert not error.retryable
    assert platform.outer_count("GET", BRIDGE) == 1
    platform.intercept(lambda _: None)
    platform.on("http-bridge", "GET", TASKS, lambda _: Reply(200))
    assert (await send(transport, TASKS))[0] == 200
    # The first call asked for the credential and the key at the same time, and ended with the key: the credential can
    # come later, and serves this call.
    assert sent(platform) == {"exchanges": 1, "keys": 2, "requests": 1, "sockets": 0}


def answer_the_key_with(platform: Platform, record: bytes) -> None:
    """Give this record in place of the key of each service, as an installation or a cache on the way would."""
    given = OuterReply(200, record, {"Content-Type": "application/octet-stream"})
    platform.intercept(lambda one: given if one.method == "GET" and one.path.endswith("/v1/hpke") else None)


async def test_a_key_of_an_earlier_version_asks_to_upgrade_the_installation_or_the_sdk_and_ends_the_call(
    platform: Platform,
) -> None:
    # A record that the earlier releases of the SDK read.
    answer_the_key_with(platform, b"HHKD\x02\x03key" + bytes(32) + (887).to_bytes(4, "big"))
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIError) as caught:
            await sdk.libraries.list()
    assert (type(caught.value), caught.value.retryable) == (ConfigurationError, False)
    assert str(caught.value) == (
        f"The key of the service at {platform.endpoint} has a version or a kind that this release of the SDK cannot "
        "read. If the installation at this address runs an earlier version of Duale AI, its administrator must "
        "upgrade it. Otherwise, install the latest release of the SDK. A cache on the way, such as a proxy, can also "
        "give an old key: check it."
    )
    assert platform.outer_count("GET", LIBRARIES_KEY) == 1


async def test_a_key_past_its_end_date_asks_to_check_the_clock_and_passes_once_the_key_is_new(
    platform: Platform,
) -> None:
    platform.rotate_key(ends_at=1_000_000_000)
    platform.on("libraries", "GET", LIBRARIES, lambda _: Reply(200, {"libraries": []}))
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIError) as caught:
            await sdk.libraries.list()
        # Each try asked for the key again.
        assert platform.outer_count("GET", LIBRARIES_KEY) == TWO_TRIES.attempts
        platform.rotate_key()
        assert await sdk.libraries.list() == ()
    assert (type(caught.value), caught.value.retryable) == (DualeAIConnectionError, True)
    assert str(caught.value) == (
        f"The key of the service at {platform.endpoint} is past its end date, by the clock of this computer. Check "
        "that clock. Otherwise, the administrator of the installation at this address must give the service a new key."
    )


async def test_a_key_that_the_encryption_cannot_read_is_named_by_its_word_and_tried_again(platform: Platform) -> None:
    answer_the_key_with(platform, b"garbage")
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(DualeAIError) as caught:
            await sdk.libraries.list()
    assert (type(caught.value), caught.value.retryable) == (DualeAIConnectionError, True)
    assert str(caught.value) == (
        f"Duale AI cannot be reached at {platform.endpoint}: discovery_response. Check this address, the network, and "
        "any proxy or firewall on the way."
    )
    assert platform.outer_count("GET", LIBRARIES_KEY) == TWO_TRIES.attempts


@pytest.mark.parametrize("content", [b"", b"altered" * 40])
async def test_an_encrypted_answer_that_was_altered_on_the_way_is_an_error_of_the_sdk(
    platform: Platform, transport: Transport, content: bytes
) -> None:
    altered = OuterReply(200, content, {"Content-Type": RESPONSE_MEDIA_TYPE})
    platform.intercept(lambda one: altered if (one.method, one.path) == ("POST", BRIDGE) else None)
    error = await failure_of(transport)
    assert type(error) is DualeAIConnectionError


async def test_a_refused_service_token_keeps_the_words_of_duale_ai(platform: Platform) -> None:
    wrong = open_transport(platform.endpoint, "dualeai_not_a_token_of_this_platform")
    error = await failure_of(wrong)
    await wrong.close()
    assert str(error) == (
        "Duale AI refused the token or a permission. Service token is not valid. (AUTHENTICATION_FAILED)"
    )
    assert not error.retryable


async def test_a_connection_that_is_lost_or_never_opens_can_be_tried_later_and_names_its_cause(
    platform: Platform, transport: Transport
) -> None:
    platform.on("http-bridge", "GET", "/v1/hpke/cut", lambda _: CUT)
    lost = await failure_of(transport, "/v1/hpke/cut")
    async with running_platform() as gone:
        nowhere = gone.endpoint
    alone = open_transport(nowhere, platform.token)
    never = await failure_of(alone)
    await alone.close()
    for error in (lost, never):
        assert (type(error), error.retryable) == (DualeAIConnectionError, True)
        assert "Check this address" in str(error)
    assert f"cannot be reached at {platform.endpoint}: the connection was closed." in str(lost)
    assert f"cannot be reached at {nowhere}: Connection refused." in str(never)


async def test_an_answer_that_stops_before_its_end_is_a_lost_connection(
    platform: Platform, transport: Transport
) -> None:
    platform.on("http-bridge", "GET", f"{TASKS}/task-0001", lambda _: ["data: 1\n\n", CUT])
    request = OutgoingRequest("GET", f"{TASKS}/task-0001", None, None)
    with pytest.raises(DualeAIConnectionError, match=r"was lost \(\w.*\)\.$") as caught:
        async with transport.send("http-bridge", lambda _: request) as answer:
            async for _ in answer.iter_sse():
                pass
    assert caught.value.retryable


async def test_a_call_that_is_given_up_leaves_no_connection(platform: Platform, transport: Transport) -> None:
    async def events() -> AsyncIterator[str]:
        yield "data: 1\n\n"
        await asyncio.Event().wait()

    async def read() -> None:
        request = OutgoingRequest("GET", "/v1/hpke/open", None, None)
        async with transport.send("http-bridge", lambda _: request) as answer:
            async for _ in answer.iter_sse():
                pass

    platform.on("http-bridge", "GET", "/v1/hpke/open", lambda _: events())
    reading = asyncio.create_task(read())
    await until(lambda: platform.open_streams == 1)
    reading.cancel()
    assert isinstance(await settled(reading), asyncio.CancelledError)
    await until(lambda: platform.open_streams == 0)


async def test_a_request_longer_than_duale_ai_opens_is_refused_before_it_leaves(
    platform: Platform, transport: Transport
) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda one: Reply(202, len(str(one.body))))
    longest = b'"' + b"x" * (8 * MEBIBYTE - 2) + b'"'
    assert await send(transport, TASKS, method="POST", body=longest) == (202, b"8388606")
    before = len(platform.outer)
    error = await failure_of(transport, body=longest + b" ")
    assert type(error) is BusinessError
    assert "8388609 bytes" in str(error)
    # The code of a service that answers 413: the caller branches on one word.
    assert (error.code, error.retryable, len(platform.outer)) == ("REQUEST_BODY_TOO_LARGE", False, before)


async def test_a_part_of_a_file_goes_to_the_storage_with_nothing_of_ours(
    platform: Platform, transport: Transport
) -> None:
    async def pieces() -> AsyncIterator[bytes]:
        yield b"ab"
        yield b"c"

    path = "/storage/part?signature=a%2Fb%2B"
    answer = await transport.put(platform.endpoint + path, 3, pieces())
    # The MD5 digest of "abc" (RFC 1321, A.5).
    assert (answer.status, answer.etag) == (200, '"900150983cd24fb0d6963f7d28e17f72"')
    [part] = platform.outer
    assert (part.method, part.path, part.body, part.headers["Content-Length"]) == ("PUT", path, b"abc", "3")
    assert {"Authorization", "Content-Type", "Transfer-Encoding"}.isdisjoint(part.headers)
    assert "dualeai" not in part.headers["User-Agent"]

    platform.intercept(lambda _: OuterReply(307, headers={"Location": f"{platform.endpoint}/elsewhere"}))
    assert (await transport.put(platform.endpoint + path, 3, pieces())).status == 307
    assert len(platform.outer) == 2, "no redirect is followed"


async def test_two_tokens_in_one_process_never_act_for_each_other(platform: Platform) -> None:
    owns = {account: open_transport(platform.endpoint, platform.token_of(account)) for account in ("stock", "night")}
    await asyncio.gather(*(send(own, f"/v1/hpke/{account}") for account, own in owns.items() for _ in range(50)))
    for own in owns.values():
        await own.close()
    assert len(platform.received) == 100
    assert all(one.identity == f"service_account:{one.path.removeprefix('/v1/hpke/')}" for one in platform.received)
    assert sent(platform)["exchanges"] == 2


async def test_a_proxy_of_a_kind_that_cannot_be_used_is_named(
    transport: Transport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "socks5://user:secret@proxy.test:1080")
    monkeypatch.setenv("NO_PROXY", "")
    error = await failure_of(transport)
    assert type(error) is ConfigurationError
    assert '"socks5"' in str(error)
    assert "secret" not in str(error)


@pytest.mark.parametrize("given", ["http://user:s3cret@{address}", "user:s3cret@{address}"])
async def test_every_request_goes_through_the_proxy_of_the_environment(
    platform: Platform, monkeypatch: pytest.MonkeyPatch, given: str
) -> None:
    platform.on("http-bridge", "GET", TASKS, lambda _: Reply(200))
    async with running_proxy() as proxy:
        monkeypatch.setenv("HTTPS_PROXY", given.format(address=proxy.address))
        transport = open_transport(platform.endpoint, platform.token)
        assert (await send(transport, TASKS))[0] == 200
        await transport.close()
        # The exchange, and the connection that the key and the request share.
        host = platform.endpoint.removeprefix("https://")
        assert [head.split("\r\n")[0] for head in proxy.heads] == [f"CONNECT {host} HTTP/1.1"] * 2
        assert all("\r\nProxy-Authorization: Basic dXNlcjpzM2NyZXQ=\r\n" in head for head in proxy.heads)

        monkeypatch.setenv("NO_PROXY", "localhost")
        direct = open_transport(platform.endpoint, platform.token)
        assert (await send(direct, TASKS))[0] == 200
        await direct.close()
        assert len(proxy.heads) == 2


@pytest.mark.parametrize("later", [False, True])
async def test_a_proxy_that_refuses_is_named_without_its_password(
    platform: Platform, monkeypatch: pytest.MonkeyPatch, *, later: bool
) -> None:
    async with running_proxy() as proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://user:s3cret@{proxy.address}")
        transport = open_transport(platform.endpoint, platform.token)
        if later:
            # The SDK has its credential, and its connection is lost.
            platform.on("http-bridge", "GET", "/v1/hpke/cut", lambda _: CUT)
            await failure_of(transport, "/v1/hpke/cut")
        proxy.refusal = "407 Proxy Authentication Required"
        error = await failure_of(transport)
        await transport.close()
    assert "(HTTP 407)" in str(error)
    assert "any proxy or firewall on the way" in str(error)
    assert "s3cret" not in "".join(traceback.format_exception(error))


async def test_the_wait_that_a_gateway_asks_for_the_credential_is_told(
    platform: Platform, transport: Transport
) -> None:
    crowded = OuterReply(429, b"<p>slow down</p>", {"Retry-After": "7"})
    platform.intercept(lambda one: crowded if (one.method, one.path) == ("POST", EXCHANGE) else None)
    error = await failure_of(transport)
    assert str(error).endswith("Try again in 7 s.")
    assert error.problem_details is not None
    assert error.problem_details.retry_after_seconds == 7


async def test_a_refusal_that_quotes_the_type_of_a_wrong_date_keeps_the_words_of_the_service(
    platform: Platform,
) -> None:
    says = 'Read "https://iana.org/assignments/http-problem-types#date".'
    platform.on("libraries", "GET", LIBRARIES, lambda _: Reply(400, problem(400, "VALIDATION_ERROR", says)))
    async with sdk_on(platform, TWO_TRIES) as sdk:
        with pytest.raises(BusinessError) as caught:
            await sdk.libraries.list()
    assert says in str(caught.value)


@pytest.mark.parametrize("wait", ["9" * 5000, "Wed, 21 Oct 2037 07:28:00 GMT", "\N{SUPERSCRIPT TWO}"])
async def test_whatever_a_proxy_writes_as_the_wait_the_failure_is_one_that_can_pass(
    platform: Platform, transport: Transport, wait: str
) -> None:
    platform.intercept(
        lambda one: (
            OuterReply(429, b"x", {"Retry-After": wait}) if (one.method, one.path) == ("POST", EXCHANGE) else None
        )
    )
    error = await failure_of(transport)
    assert type(error) is DualeAIConnectionError
    assert error.retryable
    assert "again in" not in str(error)


async def test_a_key_that_never_comes_is_named_as_a_time_limit(
    platform: Platform, transport: Transport, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The SDK leaves the limit to the encryption, which waits longer than a test should.
    monkeypatch.setattr(HPKEEndpoint, "__init__", partialmethod(HPKEEndpoint.__init__, get_timeout_s=0.1))

    async def never(one: OuterRequest) -> None:
        if one.method == "GET":
            await asyncio.Event().wait()

    platform.intercept(never)
    says = f"Duale AI cannot be reached at {platform.endpoint}: TimeoutError. Check this address, the network"
    assert str(await failure_of(transport)).startswith(says)


@pytest.mark.parametrize(
    ("tls", "says"),
    [
        # As behind a company proxy that opens TLS.
        (server_context(trustme.CA()), "unable to get local issuer certificate"),
        # The words of OpenSSL, which change with its version, and never a name of Python.
        (None, "[A-Z_]+"),
    ],
    ids=["a certificate of an unknown authority", "a server without TLS"],
)
async def test_a_failure_of_tls_is_named(tls: ssl.SSLContext | None, says: str) -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # With something unread, the system would cut the connection.
        await reader.read(2**16)
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        writer.close()

    async def part() -> AsyncIterator[bytes]:
        yield b"one"

    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=tls)
    endpoint = f"https://localhost:{server.sockets[0].getsockname()[1]}"
    to = open_transport(endpoint, "dualeai_unknown_authority")
    async with server:
        failure = await failure_of(to)
        # No part of a file goes there either.
        with pytest.raises(DualeAIConnectionError):
            await to.put(f"{endpoint}/part", 3, part())
        await to.close()
    assert isinstance(failure, DualeAIConnectionError)
    start = f"Duale AI cannot be reached at {endpoint}: "
    assert re.match(f"{start}{says}. Check this address, the network", str(failure)), failure
