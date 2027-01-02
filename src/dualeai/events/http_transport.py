"""Sends every encrypted request and every file, and opens each encrypted WebSocket.

What a service reads travels inside the encryption (HPKE, RFC 9180), so that whoever stands on the way sees neither its
path nor its content. The key of a service is used only when one of the trusted roots signed it. Files use HTTPS alone.
So does the exchange of the credential, which leaves from `_platform_token.py` with the session and the proxy of this
module.
"""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext, suppress
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, TypeAlias
from urllib.request import getproxies_environment, proxy_bypass

import aiohttp

# NOTE: another major version of hpke-http can change the bytes on the wire, so `pyproject.toml` pins the one that
# Duale AI speaks. Only this module imports the package.
from hpke_http.middleware import KeyLease  # noqa: TID251 -- this is the module
from hpke_http.middleware.aiohttp import (  # noqa: TID251 -- this is the module
    HPKEClientSession,
    HPKEEndpoint,
    HPKEStreamResponse,
    HPKEWebSocket,
    HPKEWebSocketRefusedError,
)
from hpke_http.protocol import ProtocolError, ServerKey  # noqa: TID251 -- this is the module
from hpke_http.transport import TransportError  # noqa: TID251 -- this is the module
from typing_extensions import TypeVar
from yarl import URL

from dualeai._failures import (
    SEND_LESS,
    connection_lost,
    foreign_answer,
    lost,
    outer_failure,
    refusal_error,
    system_word,
    unopened,
    unreachable,
)
from dualeai._log import log
from dualeai.events.transport import OutgoingRequest, Service, StorageAnswer, Target
from dualeai.exceptions import BusinessError, ConfigurationError, DualeAIError
from dualeai.types import ErrorCode
from dualeai.version import __version__

if TYPE_CHECKING:
    from dualeai._platform_token import Credentials, PlatformToken
    from dualeai.config import TrustedRoots

T = TypeVar("T")

Socket: TypeAlias = HPKEWebSocket
"""An open WebSocket. The encryption answers and sends its pings itself."""

USER_AGENT: Final = f"dualeai-python/{__version__}"
DUALE_AI_ENDPOINT: Final = "https://api.beta.duale.ai"
"""The address of the service of Duale AI, where a client goes when no endpoint is set."""

_MAX_REQUEST_BYTES: Final = 8 * 1024 * 1024
"""The largest request that a service of Duale AI opens. Above it, its refusal gives no reason. A service that accepts
less answers 413."""

_FAILURES: Final = (TransportError, ProtocolError, aiohttp.ClientError, OSError)
"""What the encryption, the HTTP library and the system raise. A timeout is an `OSError`."""

_UNHEARD: Final = ("outer_status", "outer_subprotocol", "network_error")
"""The codes of a WebSocket that nobody answered: something on the way refused it, or it was lost."""

_GOODBYE: Final = timedelta(seconds=1)
"""For the goodbye of the other side. One that it no longer hears must not hold what comes next."""

_KEY_ON_THE_WAY: Final = (
    "If that is done, something on the way, such as a proxy, changes the key or gives an old one: check it. If it "
    "replaced the key, it could read the service token too: replace the token."
)


_LEASES: Final[dict[tuple[str, str], KeyLease]] = {}
"""The key of each service, for all the clients of the process: a server can make one for each request. Found by address
and by the text of the trusted roots, so that no client uses a key that only the roots of another one have signed.

Each value is written at once, in one step, so threads share it without a lock, and nothing is held at `os.fork()`."""


class _ServiceKey(HPKEEndpoint):
    """The public key of one service, kept as long as its record says, with the requests and WebSockets that use it."""

    def __init__(self, url: str, roots: str, connections: "_Connections") -> None:
        # One text holds all the roots.
        super().__init__(url, trusted_roots=[roots], proxy=_proxy_of(url), connector=connections)
        self.users = 0
        self.shared_as = (url, roots)
        self._lease = _LEASES.get(self.shared_as)

    async def get_key(self) -> KeyLease:
        """Give the key that the process has, or read it. The library asks for it here, for each request."""
        if self._lease is None or not self._lease.valid():
            self._lease = _LEASES[self.shared_as] = await super().get_key()
        return self._lease


class HttpTransport:
    """The real way out. It belongs to the event loop that makes it."""

    def __init__(
        self,
        endpoint: str,
        credentials: "Credentials",
        agent_id: str | None,
        roots: "TrustedRoots",
        *,
        names_file: bool,
    ) -> None:
        self._endpoint = endpoint
        self._credentials = credentials
        self._agent_id = agent_id
        """`None` for the ID of the token's service account: the one supplied with an Agent has the ID of this Agent."""
        self._roots = roots
        self._names_file = names_file
        """Whether an error shows the path of the file of roots. The clients of one host can each have the same roots in
        another file."""
        # Finds a process that still trusts an old root, after an installation has changed it.
        log.debug(
            "The SDK uses a key of %s only when one of these roots signed it: %s.",
            endpoint,
            ", ".join(roots.fingerprints),
        )
        # Without a limit: each reader of a Task has one.
        self._connections = _Connections(limit=0)
        self._keys: dict[Service, _ServiceKey] = {}
        self._open_keys: set[_ServiceKey] = set()
        """With those that were replaced, and that a request still uses."""

    def send(
        self, service: Service, request: Callable[[Target], OutgoingRequest]
    ) -> AbstractAsyncContextManager[HPKEStreamResponse]:
        """Give what came back inside the encryption, whatever its status. Renews a refused credential once itself."""

        def ask(client: HPKEClientSession, target: Target) -> AbstractAsyncContextManager[HPKEStreamResponse]:
            one = request(target)
            # The service reads it. Outside, the encryption library takes no header of ours.
            headers = {"user-agent": USER_AGENT}
            if one.body is not None:
                headers["content-type"] = "application/json"
                if len(one.body) > _MAX_REQUEST_BYTES:
                    raise BusinessError(
                        f"The request has {len(one.body)} bytes, which is too large. {SEND_LESS}",
                        code=ErrorCode.request_body_too_large,
                    )
            if one.last_event_id is not None:
                headers["last-event-id"] = one.last_event_id
            return client.stream(one.method, self._endpoint + one.path, headers=headers, data=one.body)

        return self._answer(service, ask, patience=None)

    async def prepare(self, service: Service) -> None:
        """Get the key, by the connection that the next request uses. Raises nothing.

        Not the credential: the host asks for it at the same time, and the process shares it.
        """
        with suppress(*_FAILURES, DualeAIError):
            async with self._key_of(service) as key:
                await key.get_key()
                # The one of the library: it asks the service even when the process has the key, so a connection opens.
                await HPKEEndpoint.get_key(key)

    @asynccontextmanager
    async def socket(
        self, service: Service, path: Callable[[Target], str], *, patience: timedelta, within: timedelta
    ) -> AsyncGenerator[tuple[Socket, Target] | None, None]:
        """Open a WebSocket, and say goodbye on it at the end. A refusal of the service raises, as the one of a request.

        `None` when nobody answered, although the key of the service can be read just after: something on the way
        refuses WebSockets alone, or this one was lost. `patience` is for the credential and the key, `within` for the
        WebSocket.
        """

        @asynccontextmanager
        async def ask(
            client: HPKEClientSession, target: Target
        ) -> AsyncGenerator[tuple[Socket, Target] | HPKEWebSocketRefusedError | None, None]:
            url, headers = self._endpoint + path(target), {"user-agent": USER_AGENT}
            opened: tuple[Socket, Target] | HPKEWebSocketRefusedError | None = None
            try:
                opened = await client.ws_connect(url, headers=headers, open_timeout_s=within.total_seconds()), target
            except HPKEWebSocketRefusedError as refusal:
                opened = refusal
            except (TransportError, TimeoutError) as error:
                if isinstance(error, TransportError) and error.code not in _UNHEARD:
                    raise
                log.debug("The WebSocket did not open: %s.", _word(error))
            yield opened

        async with self._answer(service, ask, patience=patience) as opened:
            if isinstance(opened, HPKEWebSocketRefusedError):
                raise refusal_error(opened.status, opened.headers or {}, opened.body)
            if opened is not None:
                try:
                    yield opened
                finally:
                    with suppress(TimeoutError):
                        async with asyncio.timeout(_GOODBYE.total_seconds()):
                            await opened[0].close()
                return
        async with self._key_of(service) as key:
            self._forget(service, key)
            # It raises as any other request does.
            async with self._answer(service, lambda *_: nullcontext(), patience=patience):
                pass
        yield None

    @asynccontextmanager
    async def _answer(
        self,
        service: Service,
        ask: Callable[[HPKEClientSession, Target], AbstractAsyncContextManager[T]],
        *,
        patience: timedelta | None,
    ) -> AsyncGenerator[T, None]:
        """Give what `ask` gets, with a credential and a key that the service takes: each is renewed once."""
        answered = False
        try:
            for last in (False, True):
                async with self._key_of(service) as key:
                    token = await self._ready(service, key, patience)
                    target = Target(token.tenant_id, self._agent_id or token.service_account_id)
                    try:
                        async with (
                            # One for each: the credential is a value of it, so a renewal never disturbs what is open.
                            HPKEClientSession(key, token.psk.get_secret_value(), token.psk_id) as client,
                            ask(client, target) as answer,
                        ):
                            if last or not _refuses_credential(answer) or not self._credentials.refused(token.psk_id):
                                answered = True
                                yield answer
                                return
                    except TransportError as error:
                        if last or not _is_unopened(error):
                            raise
                        # The credential is revoked, the key of the service changed, or something on the way altered the
                        # request: it does not say which. Another call may have replaced the credential or the key
                        # already.
                        self._forget(service, key)
                        self._credentials.refused(token.psk_id)
        except _FAILURES as error:
            # Raised after the `except`, not in it, nor `from None`: Python would keep the error of the library on ours,
            # and a crash reporter would show the address that it quotes.
            failure = self._key_failure(error) or _failure(self._endpoint, error, answered=answered)
        raise failure

    def _address_of(self, service: Service) -> str:
        return f"{self._endpoint}/{service}/v1/hpke"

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
                    which = f"in {self._roots.file}" if self._names_file else "that the SDK trusts"
                    return ConfigurationError(
                        f"{key} is signed by none of the roots {which} ({fingerprints}). Ask the administrator of the "
                        "installation at this address for the file of its root public keys. "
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

    async def _ready(self, service: Service, key: _ServiceKey, patience: timedelta | None) -> "PlatformToken":
        """Give the credential, once the key has come too."""
        limit = asyncio.timeout(None if patience is None else patience.total_seconds())
        try:
            async with limit:
                # At the same time: the first request needs both, and the next ones have them.
                token, _ = await asyncio.gather(self._credentials.get(), key.get_key())
                return token
        except TimeoutError:
            # The key has a limit of its own.
            if patience is None or not limit.expired():
                raise
            # The library goes on with a request that nobody waits for, and the next try would wait for the same one.
            self._forget(service, key)
            failure = unreachable(self._endpoint, f"no answer in {patience.total_seconds():g} s")
        raise failure

    def _forget(self, service: Service, key: _ServiceKey) -> None:
        """Have the next call read the key again. Another one may have done it already."""
        if self._keys.get(service) is key:
            del self._keys[service]
            _LEASES.pop(key.shared_as, None)

    @asynccontextmanager
    async def _key_of(self, service: Service) -> AsyncGenerator[_ServiceKey, None]:
        key = self._keys.get(service)
        if key is None:
            key = self._keys[service] = _ServiceKey(self._address_of(service), self._roots.text, self._connections)
            self._open_keys.add(key)
        key.users += 1
        try:
            yield key
        finally:
            key.users -= 1
            # A key that was replaced leaves with its last user.
            if key.users == 0 and self._keys.get(service) is not key:
                self._open_keys.discard(key)
                await key.close()

    async def put(self, url: str, size: int, pieces: AsyncIterator[bytes]) -> StorageAnswer:
        """Send one part of a file to the address that Duale AI signed. No error quotes that address."""
        try:
            async with (
                # The caller counts the time in which nothing moves. A large part can take long.
                http_session(url, self._connections, aiohttp.ClientTimeout(total=None)) as session,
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
                ) as answer,
            ):
                return StorageAnswer(answer.status, answer.headers.get("ETag"), await answer.read())
        except _FAILURES as error:
            # Raised after the `except`, as in `send()`: the error of the library quotes the signed address.
            failure = lost(f"The file storage of Duale AI could not be reached ({system_word(error)}).")
        raise failure

    async def close(self) -> None:
        """Close every connection."""
        try:
            # First, and all at once: a close that is cancelled later leaves none.
            await self._connections.end()
        finally:
            # This wakes whoever still reads. Not a `for`: during each wait, a call that ends can take its own replaced
            # key out of the set.
            while self._open_keys:
                await self._open_keys.pop().close()


def refuses_roots(text: str) -> bool:
    """Tell a text that the encryption refuses as one or more root public keys. It says neither which nor why."""
    try:
        # The library reads the roots before the record, so an empty record fails with this code only for roots that it
        # refuses. `hpke_http.keys` reads the code in the same way.
        ServerKey.from_record(b"", [text])
    except ProtocolError as error:
        return error.code == "invalid_configuration"
    return False


class _Connections(aiohttp.TCPConnector):
    """The connections of one client, to every service and to the storage of files.

    aiohttp keeps an idle one for a few seconds. Not longer: HTTP/1.1 has no sign of life to ask for, and a request on a
    dead one waits for its whole limit.
    """

    async def close(self, **_: bool) -> None:
        """Close nothing: the library calls it at the end of each key, and the next key uses the same connections."""

    async def end(self) -> None:
        """Close every connection."""
        await super().close()


def http_session(
    url: str, connector: aiohttp.BaseConnector | None, timeout: aiohttp.ClientTimeout
) -> aiohttp.ClientSession:
    """Open a session for one address outside the encryption, without a cookie. Without a connector, it has its own."""
    return aiohttp.ClientSession(
        connector=connector,
        connector_owner=connector is None,
        cookie_jar=aiohttp.DummyCookieJar(),
        timeout=timeout,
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


def _outer_status(error: TransportError) -> int | None:
    """Give the status of a refusal outside the encryption. On a WebSocket, a close code stands for it."""
    if error.close_code is None:
        return error.status_code
    if error.close_code == aiohttp.WSCloseCode.INTERNAL_ERROR:
        return HTTPStatus.SERVICE_UNAVAILABLE
    return error.close_code - 4000


def _is_unopened(error: TransportError) -> bool:
    return error.code.startswith("outer_") and _outer_status(error) == HTTPStatus.UNPROCESSABLE_ENTITY


def _refuses_credential(answer: object) -> bool:
    """A route that asks for a stronger sign-in also answers 401, and a new credential does not repair that."""
    if not isinstance(answer, HPKEStreamResponse | HPKEWebSocketRefusedError):
        return False
    challenge = (answer.headers or {}).get("www-authenticate", "")
    return answer.status == HTTPStatus.UNAUTHORIZED and "insufficient_user_authentication" not in challenge


def _word(error: TransportError | TimeoutError) -> str:
    """Say why a WebSocket did not open. Never the text of the error, which can quote the password of a proxy."""
    if isinstance(error, TransportError) and error.status_code is not None:
        return f"HTTP {error.status_code}"
    return error.code if isinstance(error, TransportError) and error.__cause__ is None else system_word(error)


def _failure(endpoint: str, error: BaseException, *, answered: bool) -> DualeAIError:
    """Give the public error of any failure of a request."""
    if answered:
        return connection_lost(error)
    if isinstance(error, TransportError) and (status := _outer_status(error)) is not None:
        # Without the wait that a 429 can ask for: the library gives no header of an answer that it does not open. The
        # SDK then waits as it does for any busy service.
        return unopened() if _is_unopened(error) else outer_failure(status, None)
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
        return unreachable(endpoint, error.code)
    return unreachable(endpoint, system_word(error))
