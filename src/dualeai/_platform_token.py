"""The credential of each request.

The service token is exchanged for a platform token, which a call renews before its end. Only this exchange carries the
service token, and nothing ever carries the secret of the platform token: both sides compute it from the public keys
that they give each other.
"""

import asyncio
import contextvars
import random
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Final

import aiohttp
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretBytes, SecretStr

from dualeai._failures import answer_error, outer_failure, problem_of, silent, system_word, unreachable
from dualeai._log import log
from dualeai._wire import read_wire_model
from dualeai.events.http_transport import USER_AGENT, http_session
from dualeai.exceptions import DualeAIError
from dualeai.models.platform_token import PlatformTokenIssueRequest, PlatformTokenIssueResponse


@dataclass(frozen=True)
class PlatformToken:
    """What encrypts a request, and who it speaks for. Only `psk_id` travels.

    Clients with different Agents share it, so it names none.
    """

    psk_id: bytes
    """Names the token in each request. It is public."""
    psk: SecretBytes
    tenant_id: str
    service_account_id: str


@dataclass(frozen=True)
class CredentialTiming:
    """The waits of the credential. A test has shorter ones."""

    pause: timedelta
    """The least time between two renewals before the end, and between two new tokens after a refusal."""
    exchange: timedelta
    """For one exchange, which can outlive the calls that wait for it."""
    renewal: timedelta
    """How long a call waits for an exchange while the token that it holds still works."""


CREDENTIAL_TIMING: Final = CredentialTiming(
    pause=timedelta(seconds=60), exchange=timedelta(seconds=60), renewal=timedelta(seconds=5)
)


@dataclass
class _Held:
    token: PlatformToken
    renew_at: datetime
    """From then on, one call renews it, and puts this date off for the others. When that fails, the token is used as it
    is, until `ends_at`."""
    ends_at: datetime


@dataclass
class _Shelf:
    """The platform token of one service token. No timer renews it, a call does."""

    held: _Held | None = None
    exchanges: dict[asyncio.AbstractEventLoop, "asyncio.Task[_Held | DualeAIError]"] = field(default_factory=dict)
    """The one that goes on, for every call of the same event loop that needs it."""
    refusal_paused_until: float = float("-inf")
    """No new token for a refused one until then. On the clock of `time.monotonic()`."""


_SHELVES: Final[dict[tuple[str, SecretStr], _Shelf]] = {}
"""For all the clients of the process: a server can make one for each request. Found by address and whole token.

Each value is written at once, in one step, so threads share it without a lock, and nothing is held at `os.fork()`."""


class Credentials:
    """The credential of a service token, for one client."""

    def __init__(self, endpoint: str, token: SecretStr, timing: CredentialTiming) -> None:
        self._endpoint = endpoint
        self._token = token
        self._timing = timing

    async def get(self) -> PlatformToken:
        """Give a platform token that Duale AI takes now. Calls that need a new one at the same time share it."""
        shelf = self._shelf()
        held = shelf.held
        now = datetime.now(UTC)
        if held is None or now >= held.ends_at:
            return await self._renewed(shelf)
        if now < held.renew_at:
            return held.token
        held.renew_at = now + self._timing.pause
        try:
            async with asyncio.timeout(self._timing.renewal.total_seconds()):
                return await self._renewed(shelf)
        except TimeoutError:
            error = silent(self._timing.renewal)
        except DualeAIError as refusal:
            error = refusal
        minutes = round((held.ends_at - now).total_seconds() / 60)
        log.warning(
            "The access to Duale AI ends in %s min: it could not be renewed. The SDK tries again. %s",
            minutes,
            error,
            extra={"trace_id": error.trace_id},
        )
        return held.token

    def refused(self, psk_id: bytes) -> bool:
        """Forget a token that a service refused. `False` when no other one is to be expected."""
        shelf = self._shelf()
        if shelf.held is None or shelf.held.token.psk_id != psk_id:
            # Another call has already replaced it.
            return True
        if time.monotonic() < shelf.refusal_paused_until:
            return False
        shelf.refusal_paused_until = time.monotonic() + self._timing.pause.total_seconds()
        shelf.held = None
        return True

    def _shelf(self) -> _Shelf:
        key = (self._endpoint, self._token)
        if key not in _SHELVES:
            now = datetime.now(UTC)
            for other, shelf in list(_SHELVES.items()):
                if not shelf.exchanges and (shelf.held is None or shelf.held.ends_at <= now):
                    _SHELVES.pop(other, None)
        return _SHELVES.setdefault(key, _Shelf())

    async def _renewed(self, shelf: _Shelf) -> PlatformToken:
        """Wait for one exchange, which goes on when one of the calls that wait is given up."""
        loop = asyncio.get_running_loop()
        exchange = shelf.exchanges.get(loop)
        if exchange is None:
            exchange = loop.create_task(
                self._exchanged(shelf), name="dualeai: getting an access", context=contextvars.Context()
            )
            shelf.exchanges[loop] = exchange
            exchange.add_done_callback(lambda _: shelf.exchanges.pop(loop, None))
        await asyncio.wait({exchange})
        outcome = exchange.result()
        if isinstance(outcome, DualeAIError):
            # The call that waits raises a copy of its own.
            raise outcome
        return outcome.token

    async def _exchanged(self, shelf: _Shelf) -> _Held | DualeAIError:
        """Give the outcome as a value: an error that nobody waits for any more is no news."""
        limit = self._timing.exchange
        try:
            async with asyncio.timeout(limit.total_seconds()):
                held = await _issue(self._endpoint, self._token)
        except TimeoutError:
            return silent(limit)
        except DualeAIError as error:
            return error
        shelf.held = held
        return held


async def _issue(endpoint: str, token: SecretStr) -> _Held:
    """Exchange the service token.

    It follows no redirect: aiohttp would drop the token at another address, whose refusal would then hide that
    something on the way answered.
    """
    url = f"{endpoint}/profile/v1/raw/platform-token"
    key = X25519PrivateKey.generate()
    request = PlatformTokenIssueRequest(client_public_key=key.public_key().public_bytes_raw().hex())
    try:
        async with (
            # The caller has the limit.
            http_session(url, None, aiohttp.ClientTimeout()) as session,
            session.post(
                url,
                data=request.model_dump_json(exclude_unset=True).encode(),
                headers={
                    "Authorization": f"Bearer {token.get_secret_value()}",
                    "Content-Type": "application/json",
                    "User-Agent": USER_AGENT,
                },
                allow_redirects=False,
            ) as response,
        ):
            status, retry_after, data = response.status, response.headers.get("Retry-After"), await response.read()
    except aiohttp.ClientHttpProxyError as error:
        failure = outer_failure(error.status, None)
    except (aiohttp.ClientError, OSError) as error:
        failure = unreachable(endpoint, system_word(error))
    else:
        if status != HTTPStatus.CREATED:
            problem = problem_of(data)
            # Without a text of Duale AI, its status says all.
            raise outer_failure(status, retry_after) if problem is None else answer_error(status, problem)
        return _held(key, read_wire_model(PlatformTokenIssueResponse, data, "the credential"))
    # Raised out here: the error of aiohttp holds the request, whose header is the service token.
    raise failure


def _held(key: X25519PrivateKey, answer: PlatformTokenIssueResponse) -> _Held:
    left = answer.valid_until - datetime.now(UTC)
    return _Held(
        token=PlatformToken(
            psk_id=bytes.fromhex(answer.psk_id),
            psk=SecretBytes(derive_psk(key, bytes.fromhex(answer.issuer_public_key))),
            tenant_id=answer.tenant_id,
            # A service token always signs in as its account: `service_account:<ID>`.
            service_account_id=answer.identity.removeprefix("service_account:"),
        ),
        # The random part spreads the processes that started together.
        renew_at=answer.valid_until - left * (0.25 + 0.05 * random.random()),
        ends_at=answer.valid_until,
    )


def derive_psk(key: X25519PrivateKey, issuer_public_key: bytes) -> bytes:
    """X25519, then HKDF-SHA-256 (RFC 5869) without salt."""
    shared = key.exchange(X25519PublicKey.from_public_bytes(issuer_public_key))
    secret = HKDF(algorithm=SHA256(), length=32, salt=None, info=b"dualeai-platform-token/1").derive(shared)
    return b"dualeai_" + secret.hex().encode()
