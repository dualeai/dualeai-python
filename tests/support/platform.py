"""A platform on this computer: it issues credentials and opens each encrypted request as Duale AI does."""

import asyncio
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
from typing import Literal, TypeAlias, TypeVar, get_args

from aiohttp import StreamReader, web
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from hpke_http import Limits  # noqa: TID251 -- the other end of the encryption
from hpke_http.middleware.fastapi import HPKEMiddleware  # noqa: TID251 -- the other end of the encryption
from starlette.types import Message, Receive, Scope, Send

from tests.support.certificate import CA, server_context
from tests.support.roots import ENDLESS, signed_key

Service: TypeAlias = Literal["http-bridge", "libraries", "analytics"]

T = TypeVar("T")
TENANT = "acme-tenant"


class Cut(Enum):
    """The connection is lost after the request arrived."""

    CUT = "cut"


CUT = Cut.CUT


class Fault(Enum):
    """What happens to an encrypted request on its way, or at the platform before a service reads it."""

    SHORTENED = "its last byte is lost"
    TWICE = "it arrives a second time, and the SDK gets the answer to that one"
    ELSEWHERE = "it arrives at another host"
    NO_STORE = "the platform cannot tell whether it arrived before"


@dataclass(frozen=True)
class Received:
    """One request that the platform opened."""

    service: str
    method: str
    path: str
    """With its query."""
    headers: dict[str, str]
    """Without the `date` and the `host` that the encryption writes."""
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

_DATE_OUTSIDE = "Fri, 01 Jan 1999 00:00:00 GMT"
"""Whoever stands on the way can write this header, so it is wrong in every answer: the SDK must never read it."""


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
        self.faults: list[Fault] = []
        """What happens to each of the next encrypted requests."""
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
        self._servers: dict[str, HPKEMiddleware] = {}
        """Of each service: what gives its key, and opens a request."""
        self._replay_ids: set[bytes] = set()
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

    def rotate_key(self, *, ends_at: int = ENDLESS) -> None:
        """Change the key of every service, and forget the earlier one at once. `ends_at`: as in `signed_key()`."""
        for service in get_args(Service):
            self._servers[service] = HPKEMiddleware(
                self._watched,
                *signed_key(ends_at=ends_at),
                self._psk_of,
                self._is_first,
                transport_path=f"/{service}/v1/hpke",
                # As each service of Duale AI sets it.
                limits=Limits(max_request_bytes=8 * 1024 * 1024),
            )

    def clock_skew(self, ahead: timedelta) -> None:
        """Say how far the clock of this computer is ahead of the one of the platform. Negative: behind."""
        self._ahead = ahead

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
        headers = {"Date": _DATE_OUTSIDE} | answer.headers
        return web.Response(status=answer.status, body=answer.body, headers=headers)

    async def _answer(self, request: web.Request, outer: OuterRequest) -> web.StreamResponse:
        service = next((one for one in self._servers if request.path == f"/{one}/v1/hpke"), None)
        reply = OuterReply(404)
        if request.path.startswith("/storage/") and outer.method == "PUT":
            reply = OuterReply(200, headers={"ETag": f'"{hashlib.md5(outer.body).hexdigest()}"'})
        elif request.path == EXCHANGE and outer.method == "POST":
            reply = self._exchange(outer)
        elif service is not None:
            return await self._encrypted(request, service, outer)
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

    async def _encrypted(self, request: web.Request, service: str, outer: OuterRequest) -> web.StreamResponse:
        fault = self.faults.pop(0) if self.faults and outer.method == "POST" else None
        body = outer.body[:-1] if fault is Fault.SHORTENED else outer.body
        host = "elsewhere.test" if fault is Fault.ELSEWHERE else request.host
        scope: Scope = {
            "type": "http",
            "method": outer.method,
            "path": request.path,
            "headers": [(b"host", host.encode()), (b"content-type", request.content_type.encode())],
            "service": service,
            "request": request,
            "fault": fault,
        }
        response = web.StreamResponse(headers={"Date": _DATE_OUTSIDE})

        async def send(message: Message) -> None:
            if message["type"] == "http.response.start":
                response.set_status(message["status"])
                response.headers.update({name.decode(): value.decode() for name, value in message["headers"]})
                await response.prepare(request)
            else:
                await response.write(message["body"])

        if fault is Fault.TWICE:
            await self._servers[service](scope, _receiving(body), _nowhere)
        try:
            await self._servers[service](scope, _receiving(body), send)
        except RuntimeError:
            # The encryption says so of a stream that `CUT` ended.
            if request.transport is not None and not request.transport.is_closing():
                _cut(request)
                raise
        return response

    def _psk_of(self, psk_id: bytes, scope: Scope) -> bytes:
        psk, scope["identity"] = self._credentials[psk_id]
        return psk

    def _is_first(self, replay_id: bytes, _: int, scope: Scope) -> bool:
        if scope["fault"] is Fault.NO_STORE:
            raise ConnectionError
        first = replay_id not in self._replay_ids
        self._replay_ids.add(replay_id)
        return first

    async def _watched(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self._serve_opened(scope, receive, send)
        except OSError:
            # The client left.
            raise
        except Exception as error:
            self._failures.append(error)
            raise

    async def _serve_opened(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer a request as a service does, inside the encryption."""
        body = b""
        while (message := await receive())["more_body"]:
            body += message["body"]
        received = Received(
            service=scope["service"],
            method=scope["method"],
            path="?".join(part.decode() for part in (scope["raw_path"], scope["query_string"]) if part),
            headers={
                name.decode(): value.decode() for name, value in scope["headers"] if name not in (b"date", b"host")
            },
            body=json.loads(body) if body else None,
            identity=scope["identity"],
        )
        self.received.append(received)
        answer = await self._answer_to(received)
        if isinstance(answer, Cut):
            _cut(scope["request"])
            return
        # Each answer of a service has the time of Duale AI.
        headers = {"date": format_datetime(self._now(), usegmt=True)}
        if isinstance(answer, Reply):
            data = b"" if answer.json is None else json.dumps(answer.json).encode()
            headers |= ({"content-type": "application/json"} if data else {}) | answer.headers
            await send(_start(answer.status, headers))
            await send({"type": "http.response.body", "body": data})
            return
        await send(_start(200, headers | {"content-type": "text/event-stream"}))
        self.open_streams += 1
        try:
            async for block in _each(answer):
                if isinstance(block, Cut):
                    _cut(scope["request"])
                    return
                await send({"type": "http.response.body", "body": block.encode(), "more_body": True})
            await send({"type": "http.response.body"})
        finally:
            self.open_streams -= 1

    async def _answer_to(self, received: Received) -> Answer:
        for route in reversed(self._routes):
            if route.matches(received.service, received.method, received.path):
                return await _settled(route.answer(received))
        text = f"This test gives no answer to {received.method} {received.path}"
        # A code of its own: "NOT_FOUND" is an answer to status(), which would hide a wrong address.
        return Reply(404, problem(404, "NO_ANSWER_IN_THIS_TEST", text))

    def watch_connections(self, count: Callable[[], int]) -> None:
        """Take what counts the connections of the server."""
        self._connections = count

    def raise_failures(self) -> None:
        """Fail the test for a fault of what it set."""
        if self._failures:
            raise self._failures[0]


def _receiving(body: bytes) -> Receive:
    messages: list[Message] = [{"type": "http.request", "body": body}]

    async def receive() -> Message:
        if not messages:
            # The server of the platform cancels a request whose client left.
            await asyncio.Event().wait()
        return messages.pop()

    return receive


async def _nowhere(_: Message) -> None:
    pass


def _start(status: int, headers: dict[str, str]) -> Message:
    fields = [(name.encode(), value.encode()) for name, value in headers.items()]
    return {"type": "http.response.start", "status": status, "headers": fields}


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
