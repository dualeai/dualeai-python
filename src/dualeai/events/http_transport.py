"""Sends every encrypted request, and every file.

What a service reads travels inside an encrypted request (HPKE, RFC 9180), so that whoever stands on the way sees
neither its path nor its content. The key of a service is used only when one of the trusted roots signed it. Files use
HTTPS alone. So does the exchange of the credential, which leaves from `_platform_token.py` with the session and the
proxy of this module.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from types import SimpleNamespace
from typing import TYPE_CHECKING, Final
from urllib.request import getproxies_environment, proxy_bypass

import aiohttp

# NOTE: another major version of hpke-http can change the bytes on the wire, so `pyproject.toml` pins the one that
# Duale AI speaks. Only this module imports the package.
from hpke_http.middleware.aiohttp import (  # noqa: TID251 -- this is the module
    DiscoveredEndpoint,
    HPKEClientSession,
    HPKEStreamResponse,
)
from hpke_http.protocol import ProtocolError, ServerKey  # noqa: TID251 -- this is the module
from hpke_http.transport import TransportError  # noqa: TID251 -- this is the module
from yarl import URL

from dualeai._failures import (
    SEND_LESS,
    clock_error,
    connection_lost,
    foreign_answer,
    lost,
    outer_failure,
    system_word,
    unreachable,
)
from dualeai.events.transport import OutgoingRequest, Service, StorageAnswer, Target
from dualeai.exceptions import BusinessError, ConfigurationError, DualeAIError
from dualeai.types import ErrorCode
from dualeai.version import __version__

if TYPE_CHECKING:
    from dualeai._platform_token import Credentials, PlatformToken
    from dualeai.config import TrustedRoots

log = logging.getLogger("dualeai")

USER_AGENT: Final = f"dualeai-python/{__version__}"
DUALE_AI_ENDPOINT: Final = "https://api.beta.duale.ai"
"""The address of the service of Duale AI, where a client goes when no endpoint is set."""

_MAX_REQUEST_BYTES: Final = 8 * 1024 * 1024
"""Above it, the encryption answers as for a revoked credential. A service that accepts less answers 413."""

_FAILURES: Final = (TransportError, ProtocolError, aiohttp.ClientError, OSError)
"""What the encryption, the HTTP library and the system raise. A timeout is an `OSError`."""

_KEY_ON_THE_WAY: Final = (
    "If that is done, something on the way, such as a proxy, changes the key or gives an old one: check it. If it "
    "replaced the key, it could read the service token too: replace the token."
)


@dataclass
class _Outer:
    """What one HTTP answer says outside the encryption. The encryption library keeps only its status."""

    clock_gap: timedelta | None = None
    """How far Duale AI is ahead. `None` when the answer has no date."""
    retry_after: str | None = None
    replayed: bool = False
    """A 409 says that the request was already received."""


_OUTER: ContextVar[_Outer] = ContextVar("dualeai_outer")
"""Filled by the trace below, for the request that runs in this context."""


@dataclass
class _ServiceKey:
    """The public key of one service, kept as long as its record says, with the requests that use its session."""

    source: DiscoveredEndpoint
    users: int = 0


class HttpTransport:
    """The real way out. It belongs to the event loop that makes it."""

    def __init__(self, endpoint: str, credentials: "Credentials", agent_id: str | None, roots: "TrustedRoots") -> None:
        self._endpoint = endpoint
        self._credentials = credentials
        self._agent_id = agent_id
        """`None` for the ID of the token's service account: the one supplied with an Agent has the ID of this Agent."""
        self._roots = roots
        # Finds a process that still trusts an old root, after an installation has changed it.
        log.debug(
            "The SDK uses a key of %s only when one of these roots signed it: %s.",
            endpoint,
            ", ".join(roots.fingerprints),
        )
        # Without a limit: each reader of a Task holds one connection.
        self._connector = aiohttp.TCPConnector(limit=0)
        self._keys: dict[Service, _ServiceKey] = {}
        self._clock_gap = timedelta(0)
        """How far this computer's clock is from the one of Duale AI, which an encrypted answer alone can tell."""

    @asynccontextmanager
    async def send(
        self, service: Service, request: Callable[[Target], OutgoingRequest]
    ) -> AsyncGenerator[HPKEStreamResponse, None]:
        """Give the answer of the service, whatever its status. Renews a refused credential once by itself."""
        outer = _Outer()
        _OUTER.set(outer)
        answered = False
        try:
            for last in (False, True):
                async with self._key_of(service) as key:
                    # At the same time: the first request needs both, and the next ones have them.
                    token, _ = await asyncio.gather(self._credentials.get(), key.source.get_key())
                    target = Target(token.tenant_id, self._agent_id or token.service_account_id)
                    try:
                        async with self._exchange(key, token, request(target)) as answer:
                            if last or not _refuses_credential(answer) or not self._credentials.refused(token.psk_id):
                                if outer.clock_gap is not None:
                                    self._clock_gap = outer.clock_gap
                                answered = True
                                yield answer
                                return
                    except TransportError as error:
                        if answered or last or not _is_unopened(error):
                            raise
                        # The credential is revoked, or the key of the service changed: it does not say which. Another
                        # call may have replaced each of them already.
                        if self._keys.get(service) is key:
                            del self._keys[service]
                        self._credentials.refused(token.psk_id)
        except _FAILURES as error:
            # Raised after the `except`, not in it, nor `from None`: Python would keep the error of the library on ours,
            # and a crash reporter would show the address that it quotes.
            failure = self._key_failure(error) or _failure(error, outer, answered=answered)
        raise failure

    def _key_failure(self, error: BaseException) -> DualeAIError | None:
        """Give the error of a key of a service that the SDK does not use, and what corrects it. `None` for another
        failure."""
        if not isinstance(error, TransportError):
            return None
        key = f"The key of the service at {self._endpoint}"
        match error.code:
            case "expired_key":
                # Each try asks for the key again: it passes once the clock is right, or the service has a new key.
                return lost(
                    f"{key} is past its end date, by the clock of this computer. Check that clock. Otherwise, the "
                    "administrator of the installation at this address must give the service a new key."
                )
            case "unsupported_key_record":
                # The encryption gives this code for an older version and a newer one alike.
                return ConfigurationError(
                    f"{key} has a version or a kind that this release of the SDK cannot read. If the installation at "
                    "this address runs an earlier version of Duale AI, its administrator must upgrade it. Otherwise, "
                    "install the latest release of the SDK. A cache on the way, such as a proxy, can also give an old "
                    "key: check it."
                )
            case "untrusted_key":
                fingerprints = ", ".join(self._roots.fingerprints)
                if self._roots.file is not None:
                    return ConfigurationError(
                        f"{key} is signed by none of the roots in {self._roots.file} ({fingerprints}). Ask the "
                        "administrator of the installation at this address for the file of its root public keys. "
                        f"{_KEY_ON_THE_WAY}"
                    )
                repair = "Install its latest release."
                # Only a release of the SDK brings a new root of Duale AI: no file corrects a key at its own address.
                if self._endpoint != DUALE_AI_ENDPOINT:
                    repair += (
                        " For an installation of your own, set DUALEAI_TRUSTED_ROOTS_FILE, or "
                        "create_sdk(trusted_roots_file=…), to the file of its root public keys."
                    )
                return ConfigurationError(
                    f"{key} is signed by none of the roots of Duale AI that this release of the SDK knows "
                    f"({fingerprints}). {repair} {_KEY_ON_THE_WAY}"
                )
        return None

    @asynccontextmanager
    async def _exchange(
        self, key: _ServiceKey, token: "PlatformToken", request: OutgoingRequest
    ) -> AsyncGenerator[HPKEStreamResponse, None]:
        headers = {}
        if request.body is not None:
            headers["content-type"] = "application/json"
            if len(request.body) > _MAX_REQUEST_BYTES:
                raise BusinessError(
                    f"The request has {len(request.body)} bytes, which is too large. {SEND_LESS}",
                    code=ErrorCode.request_body_too_large,
                )
        if request.last_event_id is not None:
            headers["last-event-id"] = request.last_event_id
        url = self._endpoint + request.path
        async with (
            # One for each request: the credential is a value of it, so a renewal never disturbs an open stream.
            HPKEClientSession(key.source, token.psk.get_secret_value(), token.psk_id) as client,
            client.stream(request.method, url, headers=headers, data=request.body) as answer,
        ):
            yield answer

    @asynccontextmanager
    async def _key_of(self, service: Service) -> AsyncGenerator[_ServiceKey, None]:
        key = self._keys.get(service)
        if key is None:
            url = f"{self._endpoint}/{service}/v1/hpke"
            source = DiscoveredEndpoint(
                url,
                # One text holds them all.
                trusted_roots=[self._roots.text],
                connector=self._connector,
                connector_owner=False,
                trace_configs=[_trace()],
                proxy=_proxy_of(url),
            )
            key = self._keys[service] = _ServiceKey(source)
        key.users += 1
        try:
            yield key
        finally:
            key.users -= 1
            # A key that was replaced leaves with its last request.
            if key.users == 0 and self._keys.get(service) is not key:
                await key.source.close()

    async def put(self, url: str, size: int, pieces: AsyncIterator[bytes]) -> StorageAnswer:
        """Send one part of a file to the address that Duale AI signed. No error quotes that address."""
        try:
            async with (
                http_session(url, self._connector) as session,
                session.put(
                    # The signature covers the address as it is written.
                    URL(url, encoded=True),
                    data=pieces,
                    headers={"Content-Length": str(size)},
                    # aiohttp would add a type of its own, and the address is signed without one.
                    skip_auto_headers=("Content-Type",),
                    # After a 307, aiohttp would announce a body that is already read, and wait for ever. After a 303,
                    # the answer to its `GET` would pass for a stored part.
                    allow_redirects=False,
                    # The caller counts the time in which nothing moves. A large part can take long.
                    timeout=aiohttp.ClientTimeout(total=None),
                ) as answer,
            ):
                return StorageAnswer(answer.status, answer.headers.get("ETag"), await answer.read())
        except _FAILURES as error:
            # Raised after the `except`, as in `send()`: the error of the library quotes the signed address.
            failure = lost(f"The file storage of Duale AI could not be reached ({system_word(error)}).")
        raise failure

    def now(self) -> datetime:
        """Give the time at Duale AI."""
        # The header has whole seconds: a gap that small says nothing.
        return datetime.now(UTC) + (self._clock_gap if abs(self._clock_gap) > timedelta(seconds=2) else timedelta(0))

    async def close(self) -> None:
        """Close every connection."""
        for key in self._keys.values():
            await key.source.close()
        await self._connector.close()


def refuses_roots(text: str) -> bool:
    """Tell a text that the encryption refuses as one or more root public keys. It says neither which nor why."""
    try:
        # The library reads the roots before the record, so an empty record fails with this code only for roots that it
        # refuses. `hpke_http.keys` reads the code in the same way.
        ServerKey.from_record(b"", [text])
    except ProtocolError as error:
        return error.code == "invalid_configuration"
    return False


def http_session(url: str, connector: aiohttp.BaseConnector | None) -> aiohttp.ClientSession:
    """Open a session for one address outside the encryption, without a cookie. Without a connector, it has its own."""
    return aiohttp.ClientSession(
        connector=connector,
        connector_owner=connector is None,
        cookie_jar=aiohttp.DummyCookieJar(),
        proxy=_proxy_of(url),
    )


def _proxy_of(url: str) -> URL | None:
    """Read the proxy for an address: `HTTPS_PROXY`, unless `NO_PROXY` names its host.

    The proxies of the system stay out: to ask macOS for them kills a process that was forked after its parent did. The
    password stays in the address: no error of the HTTP library, which would quote it, leaves this package.
    """
    proxy = getproxies_environment().get("https")
    # With one of these variables set, Python too reads `NO_PROXY` alone.
    if not proxy or proxy_bypass(URL(url).host or ""):
        return None
    address = URL(proxy if "://" in proxy else f"http://{proxy}")
    if address.scheme not in ("http", "https"):
        raise ConfigurationError(
            f'HTTPS_PROXY names a proxy of the kind "{address.scheme}", which the SDK cannot use. Give one that starts '
            'with "http://".'
        )
    return address


def _gap_to(date: str) -> timedelta | None:
    """Say how far this computer's clock is from the header `Date`, unless something on the way wrote no date there."""
    try:
        told = parsedate_to_datetime(date)
    except ValueError:
        return None
    # Without a zone, it is in UTC, as every date of HTTP.
    return told.replace(tzinfo=told.tzinfo or UTC) - datetime.now(UTC)


def _trace() -> aiohttp.TraceConfig:
    """Do what the encryption library does not: name the SDK, and keep what an answer says outside."""

    async def on_start(_: aiohttp.ClientSession, __: SimpleNamespace, sent: aiohttp.TraceRequestStartParams) -> None:
        sent.headers["User-Agent"] = USER_AGENT

    async def on_end(_: aiohttp.ClientSession, __: SimpleNamespace, got: aiohttp.TraceRequestEndParams) -> None:
        outer = _OUTER.get()
        headers = got.response.headers
        outer.retry_after = headers.get("Retry-After")
        # The answer that gives a key can come from a cache, with the date of another day.
        if got.method == "POST" and "Date" in headers:
            outer.clock_gap = _gap_to(headers["Date"])
        if got.response.status == HTTPStatus.CONFLICT:
            outer.replayed = b"replay" in await got.response.content.read(1024)

    trace = aiohttp.TraceConfig()
    trace.on_request_start.append(on_start)
    trace.on_request_end.append(on_end)
    return trace


def _is_unopened(error: TransportError) -> bool:
    return error.code == "outer_status" and error.status_code == HTTPStatus.BAD_REQUEST


def _refuses_credential(answer: HPKEStreamResponse) -> bool:
    """A route that asks for a stronger sign-in also answers 401, and a new credential does not repair that."""
    challenge = answer.headers.get("www-authenticate", "")
    return answer.status == HTTPStatus.UNAUTHORIZED and "insufficient_user_authentication" not in challenge


def _failure(error: BaseException, outer: _Outer, *, answered: bool) -> DualeAIError:
    """Give the public error of any failure of a request."""
    if answered:
        return connection_lost(error)
    if isinstance(error, TransportError) and error.status_code is not None:
        return _status_failure(error, error.status_code, outer)
    # An answer came that the library cannot use: it then gives neither its status nor a cause.
    if isinstance(error, TransportError) and error.__cause__ is None:
        # NOTE: the library raises a few other errors without a cause, such as `discovery_expired`, which read as this.
        return foreign_answer()
    if isinstance(error.__cause__, aiohttp.ClientHttpProxyError):
        return outer_failure(error.__cause__.status, None)
    # What the encryption refused, it names with the code of the error that it raises, such as `discovery_response`.
    if isinstance(error, ProtocolError) or (
        isinstance(error, TransportError) and isinstance(error.__cause__, ProtocolError)
    ):
        return unreachable(error.code)
    return unreachable(system_word(error))


def _status_failure(error: TransportError, status: int, outer: _Outer) -> DualeAIError:
    if _is_unopened(error):
        return lost("Duale AI could not open an encrypted request.")
    if error.code == "outer_status" and status == HTTPStatus.CONFLICT:
        # The encryption answers 409 for two reasons: the request was already received, when something on the way sent
        # it twice, or its time is too far from the clock of Duale AI. The next try is another request.
        return lost("Duale AI received a request twice.") if outer.replayed else clock_error(outer.clock_gap)
    return outer_failure(status, outer.retry_after)
