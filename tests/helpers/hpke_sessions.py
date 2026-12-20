"""A connected `HTTPTransport` whose tunnels answer from a script, finite replies and server-sent streams alike."""

import json
import weakref
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

import aiohttp
import pytest
from hpke_http.middleware.aiohttp import HPKEResponse
from yarl import URL

import dualeai.events.http_transport as transport_module
from dualeai._platform_token import PlatformToken
from dualeai.events.http_transport import HTTPTransport

TOKEN = "dualeai_test_v3_token_padded_beyond_32_bytes"
TENANT = "tenant-test"
BASE = f"https://api.example.test/v1/hpke/tenants/{TENANT}"


def hpke_response(status: int, body: object = None) -> HPKEResponse:
    payload = b"" if body is None else json.dumps(body).encode()
    return HPKEResponse(
        status=status,
        headers=[("content-type", "application/json")],
        body=payload,
        url=URL(BASE),
        method="GET",
    )


def accepted_submission() -> HPKEResponse:
    """The Platform's answer to an accepted submission: 202 with no body."""
    return hpke_response(202)


@dataclass
class Call:
    method: str
    url: str
    headers: dict[str, str]
    params: dict[str, str] | None
    body: object


class FiniteSession:
    def __init__(self, responses: Sequence[HPKEResponse | BaseException]) -> None:
        self.responses = list(responses)
        self.calls: list[Call] = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def request(self, method, url, *, headers=None, params=None, json=None):
        self.calls.append(Call(method, url, dict(headers or {}), dict(params) if params else None, json))
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


STUB_TOKEN = PlatformToken(
    psk_id=b"\x11" * 64,
    psk=b"dualeai_" + b"0" * 64,
    valid_until=datetime(2099, 1, 1, tzinfo=timezone.utc),
)
"""One credential for every stubbed transport, far from its replacement bands."""


REPLACEMENT_TOKEN = PlatformToken(
    psk_id=b"\x22" * 64,
    psk=b"dualeai_" + b"1" * 64,
    valid_until=datetime(2099, 1, 1, tzinfo=timezone.utc),
)
"""What the owner hands back after a service refuses the first one.

A DIFFERENT IDENTIFIER, so a test can tell a re-keyed tunnel from a reused one.
With one token the transport could skip the rebuild entirely and still pass.
"""


class HeldToken:
    """A credential owner holding one token, and a second after a refusal.

    Stands in for `PlatformTokenProvider`, whose own replacement bands are
    proved in `test_platform_token_rotation.py`. Here only the transport's
    reaction matters: what it does when a service rejects what it presented.
    """

    def __init__(self) -> None:
        self.refusals = 0

    async def get(self) -> PlatformToken:
        return REPLACEMENT_TOKEN if self.refusals else STUB_TOKEN

    def invalidate(self) -> None:
        self.refusals += 1


@asynccontextmanager
async def _source(*_args: object, **_kwargs: object) -> AsyncIterator[object]:
    """Stands in for `DiscoveredEndpoint`, so connecting reaches no network."""
    yield object()


_TOKENS_OF: "weakref.WeakKeyDictionary[HTTPTransport, HeldToken]" = weakref.WeakKeyDictionary()
"""The credential owner each transport `as_connected` opened was given, for the cases that observe it."""

OPENED: list[HTTPTransport] = []
"""Every transport `as_connected` opened, disconnected after each case by the `disconnect_opened_transports` fixture."""


def tokens_of(transport: HTTPTransport) -> HeldToken:
    return _TOKENS_OF[transport]


async def as_connected(transport: HTTPTransport, *, bridge: object, library: object) -> HeldToken:
    """Open `transport` through `connect()`, its network substitution points standing in for the peers.

    `connect()` binds the first tunnel pair from the token the owner holds, so a later request reuses
    `bridge` and `library` unless the owner hands back a different token.
    """
    tokens = HeldToken()
    sessions = [bridge, library]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transport_module, "make_connector", aiohttp.TCPConnector)
        patch.setattr(transport_module, "PlatformTokenProvider", lambda *_args: tokens)
        patch.setattr(transport_module, "DiscoveredEndpoint", _source)
        patch.setattr(transport_module, "HPKEClientSession", lambda *_args: sessions.pop(0))
        await transport.connect()
    OPENED.append(transport)
    _TOKENS_OF[transport] = tokens
    return tokens


class StreamReply:
    def __init__(self, blocks: list[bytes | BaseException], *, status: int = 200, mode: str = "sse") -> None:
        self.blocks = blocks
        self.status = status
        self.mode = mode
        self.closed = False

    async def read(self) -> bytes:
        chunks = []
        for block in self.blocks:
            if isinstance(block, BaseException):
                raise block
            chunks.append(block)
        return b"".join(chunks)

    async def iter_sse(self) -> AsyncIterator[bytes]:
        for block in self.blocks:
            if isinstance(block, BaseException):
                raise block
            yield block

    async def aclose(self) -> None:
        self.closed = True


class _StreamContext:
    def __init__(self, result: StreamReply | BaseException) -> None:
        self.result = result

    async def __aenter__(self) -> StreamReply:
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    async def __aexit__(self, *_args: object) -> None:
        if isinstance(self.result, StreamReply):
            await self.result.aclose()


class StreamSession(FiniteSession):
    """Answers every call, finite or streamed, from one script in call order."""

    def __init__(self, results: list[HPKEResponse | StreamReply | BaseException]) -> None:
        super().__init__([])
        self.results = results

    async def request(self, method, url, *, headers=None, params=None, json=None):
        self.calls.append(Call(method, url, dict(headers or {}), dict(params) if params else None, json))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        assert isinstance(result, HPKEResponse), "a finite request reads a finite reply"
        return result

    def stream(self, method, url, *, headers=None, json=None, timeout=None):
        self.calls.append(Call(method, url, dict(headers or {}), None, json))
        result = self.results.pop(0)
        assert not isinstance(result, HPKEResponse), "a stream reads a streamed reply"
        return _StreamContext(result)


async def with_stream_session(
    results: list[HPKEResponse | StreamReply | BaseException],
) -> tuple[HTTPTransport, StreamSession]:
    transport = HTTPTransport("https://api.example.test", TOKEN)
    session = StreamSession(results)
    await as_connected(transport, bridge=session, library=FiniteSession([]))
    return transport, session
