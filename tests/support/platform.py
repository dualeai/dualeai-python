"""A platform on this computer: it issues credentials and opens each encrypted request as Duale AI does."""

import hashlib
import inspect
import json
import re
import secrets
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from enum import Enum
from typing import Literal, TypeAlias, TypeVar

from aiohttp import StreamReader, web
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from hpke_http.protocol import (  # noqa: TID251 -- the other end of the encryption
    Header,
    OpenedRequest,
    ProtocolError,
    Response,
    Server,
    generate_key_pair,
)
from hpke_http.transport import (  # noqa: TID251 -- the other end of the encryption
    REQUEST_MEDIA_TYPE,
    RESPONSE_MEDIA_TYPE,
)

from tests.support.certificate import CA, server_context

Service: TypeAlias = Literal["http-bridge", "libraries"]

T = TypeVar("T")
TENANT = "acme-tenant"


class Cut(Enum):
    """The connection is lost after the request arrived."""

    CUT = "cut"


CUT = Cut.CUT


@dataclass(frozen=True)
class Received:
    """One request that the platform opened."""

    service: str
    method: str
    path: str
    """With its query."""
    headers: dict[str, str]
    body: object
    """Read from JSON. `None` when the request has no body."""
    identity: str
    """Whom its credential speaks for, such as `service_account:stock-desk`."""


@dataclass(frozen=True)
class Reply:
    """One whole answer of a service."""

    status: int
    json: object = None
    headers: dict[str, str] = field(default_factory=dict)


Events: TypeAlias = Iterable[str | Cut] | AsyncIterable[str | Cut]
"""Each string is one whole block of server-sent events. `CUT` loses the connection there."""
Answer: TypeAlias = Reply | Events | Cut
Handler: TypeAlias = Callable[[Received], Answer | Awaitable[Answer]]


@dataclass(frozen=True)
class OuterRequest:
    """One HTTP request as anybody on the way sees it: an exchange, a key, an encrypted request, or a part of a file."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class OuterReply:
    """One whole answer outside the encryption."""

    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)


Take: TypeAlias = Callable[[StreamReader, int], Awaitable[bytes | OuterReply]]
"""Reads a part of this many bytes and gives it, or gives the answer of the storage before the part has arrived."""
OuterAnswer: TypeAlias = OuterReply | Cut | None
Interceptor: TypeAlias = Callable[[OuterRequest], OuterAnswer | Awaitable[OuterAnswer]]

EXCHANGE = "/profile/v1/raw/platform-token"
BRIDGE = "/http-bridge/v1/hpke"


@dataclass(frozen=True)
class _Route:
    service: Service
    method: str
    path: str | re.Pattern[str]
    answer: Handler

    def matches(self, service: str, method: str, path: str) -> bool:
        if (self.service, self.method) != (service, method):
            return False
        if isinstance(self.path, str):
            return self.path == path.partition("?")[0]
        return self.path.search(path) is not None


class Platform:
    """What a test sets, and what it reads afterwards."""

    def __init__(self) -> None:
        self.endpoint = ""
        self.received: list[Received] = []
        """Each opened request, in order."""
        self.outer: list[OuterRequest] = []
        """Each HTTP request, in order."""
        self.take: Take = lambda reader, _: reader.read()
        """How the storage takes a part. A test can take it slowly, or refuse it on its way."""
        self.open_streams = 0
        self.lifetime = timedelta(hours=8)
        """Of the next credentials."""
        # The SDK keeps the credential of a token for the whole process: a new platform needs a new token.
        self._token_prefix = f"dualeai_{secrets.token_hex(8)}_"
        self._issuer = X25519PrivateKey.generate()
        self._credentials: dict[bytes, tuple[bytes, str]] = {}
        self._routes: list[_Route] = []
        self._interceptor: Interceptor = lambda _: None
        self._ahead = timedelta(0)
        self._dateless = False
        self._servers: dict[str, tuple[bytes, Server]] = {}
        """Of each service: the name of its key, and what opens a request."""
        self._failures: list[BaseException] = []
        self._connections: Callable[[], int] = lambda: 0
        self.rotate_key()

    # What a test sets

    @property
    def token(self) -> str:
        """A token of the service account supplied with the Agent `stock-desk`. No other platform accepts it."""
        return self.token_of("stock-desk")

    def token_of(self, service_account_id: str) -> str:
        """A token of any other service account of the same Tenant."""
        return self._token_prefix + service_account_id

    def on(self, service: Service, method: str, path: str | re.Pattern[str], answer: Handler) -> None:
        """Answer a request. A string is the path without its query, a pattern reads all of it. The last one wins."""
        self._routes.append(_Route(service, method, path, answer))

    def intercept(self, answer: Interceptor) -> None:
        """Answer in the place of the platform, as a proxy on the way would, each time that `answer` gives something."""
        self._interceptor = answer

    def revoke(self) -> None:
        """Forget every credential issued so far. The service token still gives a new one."""
        self._credentials.clear()

    def rotate_key(self) -> None:
        """Change the key of every service, and forget the earlier one at once."""
        for service in ("http-bridge", "libraries"):
            key_id = secrets.token_bytes(16)
            self._servers[service] = (key_id, Server(generate_key_pair().private_key, key_id))

    def clock_skew(self, ahead: timedelta) -> None:
        """Say how far the clock of this computer is ahead of the one of the platform. Negative: behind."""
        self._ahead = ahead

    def hide_date(self) -> None:
        """Answer the encrypted requests without the header `Date`, as after a proxy that takes it away."""
        self._dateless = True

    async def before_the_headers(self, request: web.Request, response: web.StreamResponse) -> None:
        """Change the headers that the server itself adds."""
        if self._dateless and request.method == "POST":
            del response.headers["Date"]

    # What a test reads

    @property
    def every_secret(self) -> list[str]:
        """What only the SDK and Duale AI know: the service token, and the secret of each credential."""
        return [self.token, *(psk.decode().removeprefix("dualeai_") for psk, _ in self._credentials.values())]

    def outer_count(self, method: str, path: str) -> int:
        """How many HTTP requests of one kind arrived."""
        return sum((one.method, one.path) == (method, path) for one in self.outer)

    def bodies(self, path: str) -> list[object]:
        """The bodies that were posted to one path, in order."""
        return [one.body for one in self.received if (one.method, one.path) == ("POST", path)]

    def connections(self) -> int:
        """How many connections are open now, each kept for the next request."""
        return self._connections()

    # How it answers

    def _now(self) -> datetime:
        return datetime.now(UTC) - self._ahead

    async def serve(self, request: web.Request) -> web.StreamResponse:
        """Answer one HTTP request."""
        if request.method == "PUT":
            body = await self.take(request.content, int(request.headers["Content-Length"]))
        else:
            body = await request.read()
        if isinstance(body, OuterReply):
            return self._outer_response(request, body)
        outer = OuterRequest(request.method, request.path_qs, dict(request.headers), body)
        self.outer.append(outer)
        try:
            answer = await _settled(self._interceptor(outer))
            if answer is None:
                return await self._answer(request, outer)
        except (ConnectionError, TimeoutError):
            raise
        except Exception as error:  # noqa: BLE001 -- the fixture raises it at the end of the test
            self._failures.append(error)
            return web.Response(status=500)
        return self._outer_response(request, answer)

    def _outer_response(self, request: web.Request, answer: OuterReply | Cut) -> web.Response:
        if isinstance(answer, Cut):
            _cut(request)
            return web.Response()
        headers = {"Date": format_datetime(self._now(), usegmt=True)} | answer.headers
        return web.Response(status=answer.status, body=answer.body, headers=headers)

    async def _answer(self, request: web.Request, outer: OuterRequest) -> web.StreamResponse:
        service = next((one for one in self._servers if request.path == f"/{one}/v1/hpke"), None)
        reply = OuterReply(404)
        if request.path.startswith("/storage/") and outer.method == "PUT":
            reply = OuterReply(200, headers={"ETag": f'"{hashlib.md5(outer.body).hexdigest()}"'})
        elif request.path == EXCHANGE and outer.method == "POST":
            reply = self._exchange(outer)
        elif service is not None and outer.method == "GET":
            key_id, server = self._servers[service]
            record = b"HHKD\x02" + bytes((len(key_id),)) + key_id + server.public_key
            reply = OuterReply(200, record + (887).to_bytes(4, "big"), {"Content-Type": "application/octet-stream"})
        elif service is not None and request.content_type == REQUEST_MEDIA_TYPE:
            return await self._protected(request, service, outer.body)
        return self._outer_response(request, reply)

    def _exchange(self, outer: OuterRequest) -> OuterReply:
        token = outer.headers.get("Authorization", "").removeprefix("Bearer ")
        if not token.startswith(self._token_prefix):
            return refused(401, "AUTHENTICATION_FAILED", "Service token is not valid")
        public_key = X25519PublicKey.from_public_bytes(bytes.fromhex(json.loads(outer.body)["client_public_key"]))
        # As the SDK derives it. The credential tests settle it for both, with a value calculated outside this package.
        shared = self._issuer.exchange(public_key)
        psk = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"dualeai-platform-token/1").derive(shared)
        psk_id = secrets.token_bytes(64)
        identity = f"service_account:{token.removeprefix(self._token_prefix)}"
        self._credentials[psk_id] = (b"dualeai_" + psk.hex().encode(), identity)
        answer = {
            "psk_id": psk_id.hex(),
            "issuer_public_key": self._issuer.public_key().public_bytes_raw().hex(),
            "identity": identity,
            "tenant_id": TENANT,
            "assurance_level": "aal2",
            "valid_until": (self._now() + self.lifetime).isoformat(),
            "added_by_a_later_version": True,
        }
        return OuterReply(201, json.dumps(answer).encode(), {"Content-Type": "application/json"})

    async def _protected(self, request: web.Request, service: str, envelope: bytes) -> web.StreamResponse:
        # The encryption reads the clock of the computer, so the platform applies its own rule for another clock.
        if not timedelta(seconds=-330) <= self._ahead <= timedelta(seconds=30):
            return self._outer_response(request, OuterReply(409, b"protected request time rejected"))
        try:
            parsed = self._servers[service][1].preparse(envelope)
            psk, identity = self._credentials[bytes(parsed.psk_id)]
            opened = parsed.authenticate(psk).admit(accepted=True)
        except (ProtocolError, KeyError):
            return self._outer_response(request, OuterReply(400, b"invalid protected request"))
        head, body = opened.request, bytes(opened.request.body)
        received = Received(
            service=service,
            method=head.method.value,
            path=head.path,
            headers={one.name: one.value for one in head.headers},
            body=json.loads(body) if body else None,
            identity=identity,
        )
        self.received.append(received)
        route = next((one for one in reversed(self._routes) if one.matches(service, received.method, head.path)), None)
        if route is None:
            text = f"This test gives no answer to {received.method} {head.path}"
            answer: Answer = Reply(404, problem(404, "NOT_FOUND", text))
        else:
            answer = await _settled(route.answer(received))
        if isinstance(answer, Cut):
            _cut(request)
            return web.Response()
        if isinstance(answer, Reply):
            data = b"" if answer.json is None else json.dumps(answer.json).encode()
            headers = ({"content-type": "application/json"} if data else {}) | answer.headers
            fields = tuple(Header(name, value) for name, value in headers.items())
            sealed = opened.protect_response(Response(answer.status, fields, data))
            return self._outer_response(request, OuterReply(200, sealed, {"Content-Type": RESPONSE_MEDIA_TYPE}))
        return await self._stream(request, opened, answer)

    async def _stream(self, request: web.Request, opened: OpenedRequest, events: Events) -> web.StreamResponse:
        sealer, start = opened.into_sealer(200, (Header("content-type", "text/event-stream"),))
        date = format_datetime(self._now(), usegmt=True)
        response = web.StreamResponse(headers={"Content-Type": RESPONSE_MEDIA_TYPE, "Date": date})
        self.open_streams += 1
        try:
            await response.prepare(request)
            await response.write(start)
            async for block in _each(events):
                if isinstance(block, Cut):
                    _cut(request)
                    return response
                await response.write(sealer.seal_sse_block(block.encode()))
            await response.write(sealer.finish())
            await response.write_eof()
        finally:
            self.open_streams -= 1
        return response

    def watch_connections(self, count: Callable[[], int]) -> None:
        """Take what counts the connections of the server."""
        self._connections = count

    def raise_failures(self) -> None:
        """Fail the test for a fault of what it set."""
        if self._failures:
            raise self._failures[0]


def _cut(request: web.Request) -> None:
    if request.transport is not None:
        request.transport.abort()


async def _settled(value: T | Awaitable[T]) -> T:
    return await value if inspect.isawaitable(value) else value


async def _each(events: Events) -> AsyncIterator[str | Cut]:
    if isinstance(events, AsyncIterable):
        async for block in events:
            yield block
    else:
        for block in events:
            yield block


def problem(status: int, code: str, detail: str, **more: object) -> dict[str, object]:
    """Why Duale AI refuses a request, in the form that it gives."""
    return {"type": "about:blank", "title": "Refused", "status": status, "detail": detail, "error_code": code, **more}


def refused(status: int, code: str, detail: str, **more: object) -> OuterReply:
    """A refusal with the words of Duale AI, outside the encryption."""
    return OuterReply(status, json.dumps(problem(status, code, detail, **more)).encode())


@asynccontextmanager
async def running_platform() -> AsyncGenerator[Platform]:
    """Start a platform in the event loop that runs, and stop it."""
    platform = Platform()
    app = web.Application(client_max_size=64 * 2**20)
    app.router.add_route("*", "/{path:.*}", platform.serve)
    app.on_response_prepare.append(platform.before_the_headers)
    runner = web.AppRunner(app, shutdown_timeout=0.1, handler_cancellation=True, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_context(CA)).start()
        server = runner.server
        assert server is not None
        platform.watch_connections(lambda: len(server.connections))
        platform.endpoint = f"https://localhost:{runner.addresses[0][1]}"
        yield platform
    finally:
        await runner.cleanup()
    platform.raise_failures()
