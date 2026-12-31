"""The credential: one exchange for a process, renewed in time, and never shown."""

import asyncio
import gc
import json
import logging
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from importlib.metadata import version
from types import SimpleNamespace
from typing import Self

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from pydantic import SecretStr

from dualeai import _platform_token
from dualeai._platform_token import CREDENTIAL_TIMING, Credentials, derive_psk
from dualeai.exceptions import DualeAIConnectionError
from tests.support.platform import EXCHANGE, OuterRequest, Platform, refused


def stock_desk(platform: Platform) -> Credentials:
    return Credentials(platform.endpoint, SecretStr(platform.token), CREDENTIAL_TIMING)


class Clock:
    """Moves the two clocks that the credential reads."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ahead = timedelta(0)
        start = datetime.now(UTC).timestamp()
        outer = self

        class Moved(datetime):
            @classmethod
            def now(cls, tz: tzinfo | None = None) -> Self:
                return cls.fromtimestamp(start + outer.ahead.total_seconds(), tz)

        monkeypatch.setattr(_platform_token, "datetime", Moved)
        monkeypatch.setattr(
            _platform_token, "time", SimpleNamespace(monotonic=lambda: 1000.0 + self.ahead.total_seconds())
        )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


def test_the_secret_is_the_one_of_the_other_implementation() -> None:
    # The JavaScript SDK computes it with the encryption of the runtime: the same keys, the same secret.
    issuer = bytes.fromhex("ce8d3ad1ccb633ec7b70c17814a5c76ecd029685050d344745ba05870e587d59")
    secret = derive_psk(X25519PrivateKey.from_private_bytes(b"\x77" * 32), issuer)
    assert secret == b"dualeai_6022dc966a28a0bcb0989f498d97424aa6fba22d096906b5aa50cc5a77fea81d"


async def test_a_service_token_says_alone_whom_it_acts_for(platform: Platform) -> None:
    token = await stock_desk(platform).get()
    assert (token.tenant_id, token.service_account_id) == ("acme-tenant", "stock-desk")
    [request] = platform.outer
    assert request.headers["Authorization"] == f"Bearer {platform.token}"
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["User-Agent"] == f"dualeai-python/{version('dualeai')}"
    assert list(json.loads(request.body)) == ["client_public_key"]


async def test_every_client_of_one_token_shares_one_exchange(platform: Platform) -> None:
    clients = [stock_desk(platform) for _ in range(4)]
    tokens = await asyncio.gather(*(client.get() for client in clients for _ in range(25)))
    assert len({token.psk_id for token in tokens}) == 1
    assert platform.outer_count("POST", EXCHANGE) == 1


async def test_threads_with_a_loop_each_get_a_credential_that_works_and_share_the_next_one(platform: Platform) -> None:
    def in_a_loop_of_its_own() -> bytes:
        return asyncio.run(stock_desk(platform).get()).psk_id

    with ThreadPoolExecutor(4) as pool:
        loop = asyncio.get_running_loop()
        first = await asyncio.gather(*(loop.run_in_executor(pool, in_a_loop_of_its_own) for _ in range(4)))
        # An exchange belongs to the loop that started it, so four at the very same time can make four.
        exchanges = platform.outer_count("POST", EXCHANGE)
        assert 1 <= exchanges <= 4
        after = await asyncio.gather(*(loop.run_in_executor(pool, in_a_loop_of_its_own) for _ in range(4)))
    assert len(set(after)) == 1
    assert set(after) <= set(first)
    assert platform.outer_count("POST", EXCHANGE) == exchanges


async def test_a_credential_near_its_end_is_renewed_by_one_call_while_the_others_use_it(
    platform: Platform, clock: Clock
) -> None:
    credentials = stock_desk(platform)
    first = await credentials.get()
    clock.ahead = timedelta(minutes=1)
    assert await credentials.get() == first
    clock.ahead = timedelta(hours=7, minutes=50)
    tokens = await asyncio.gather(*(credentials.get() for _ in range(20)))
    assert tokens.count(first) == 19
    assert platform.outer_count("POST", EXCHANGE) == 2
    assert await credentials.get() != first
    assert platform.outer_count("POST", EXCHANGE) == 2


async def test_while_a_renewal_fails_the_credential_is_used_to_its_end_with_one_warning_for_each_pause(
    platform: Platform, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    credentials = stock_desk(platform)
    first = await credentials.get()
    trace = "0af7651916cd43dd8448eb211c80319c"
    platform.intercept(lambda _: refused(503, "SERVICE_UNAVAILABLE", "Try again", trace_id=trace))
    with caplog.at_level(logging.DEBUG, "dualeai"):
        for tries in (1, 2):
            clock.ahead = timedelta(hours=7, minutes=50) + (tries - 1) * CREDENTIAL_TIMING.pause
            assert [await credentials.get() for _ in range(5)] == [first] * 5
            assert (platform.outer_count("POST", EXCHANGE), len(caplog.records)) == (1 + tries, tries)
    assert "ends in 10 min" in caplog.records[0].getMessage()
    assert "Try again. (SERVICE_UNAVAILABLE, " in caplog.records[0].getMessage()
    assert vars(caplog.records[0])["trace_id"] == trace
    for secret in (platform.token, first.psk.get_secret_value().decode()):
        assert secret not in caplog.text

    clock.ahead = timedelta(hours=8, minutes=1)
    with pytest.raises(DualeAIConnectionError):
        await credentials.get()
    platform.intercept(lambda _: None)
    assert await credentials.get() != first


async def test_an_exchange_that_gets_no_answer_ends_in_an_error_and_the_next_call_makes_another(
    platform: Platform,
) -> None:
    timing = replace(CREDENTIAL_TIMING, exchange=timedelta(seconds=0.2))
    credentials = Credentials(platform.endpoint, SecretStr(platform.token), timing)

    async def never(_: OuterRequest) -> None:
        await asyncio.sleep(60)

    platform.intercept(never)
    with pytest.raises(DualeAIConnectionError):
        async with asyncio.timeout(10):
            await credentials.get()
    platform.intercept(lambda _: None)
    # The same credential, with the usual limit: this one can be too short for a busy computer.
    assert await stock_desk(platform).get()


async def test_a_server_with_many_tokens_forgets_those_that_ended_and_no_other(platform: Platform) -> None:
    def desk(name: str) -> Credentials:
        return Credentials(platform.endpoint, SecretStr(platform.token_of(name)), CREDENTIAL_TIMING)

    kept = await stock_desk(platform).get()
    platform.lifetime = timedelta(0)
    ended = weakref.ref(await desk("night-desk").get())
    await desk("another-desk").get()
    gc.collect()
    assert ended() is None
    assert await stock_desk(platform).get() == kept


async def test_a_renewal_that_gets_no_answer_never_holds_the_calls_and_still_serves_the_next_ones(
    platform: Platform, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    timing = replace(CREDENTIAL_TIMING, renewal=timedelta(seconds=0.05))
    credentials = Credentials(platform.endpoint, SecretStr(platform.token), timing)
    first = await credentials.get()
    answers = asyncio.Event()

    async def slowly(_: OuterRequest) -> None:
        await answers.wait()

    platform.intercept(slowly)
    clock.ahead = timedelta(hours=7, minutes=50)
    assert [await credentials.get() for _ in range(5)] == [first] * 5
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    answers.set()
    async with asyncio.timeout(10):
        while await credentials.get() == first:  # noqa: ASYNC110 -- nothing tells the end of the exchange
            await asyncio.sleep(0.001)
    assert platform.outer_count("POST", EXCHANGE) == 2


async def test_an_exchange_goes_on_when_a_call_that_waits_for_it_is_given_up(platform: Platform) -> None:
    arrived, answer = asyncio.Event(), asyncio.Event()

    async def late(_: object) -> None:
        arrived.set()
        await answer.wait()

    platform.intercept(late)
    credentials = stock_desk(platform)
    given_up = asyncio.create_task(credentials.get())
    patient = asyncio.create_task(credentials.get())
    await arrived.wait()
    given_up.cancel()
    with pytest.raises(asyncio.CancelledError):
        await given_up
    answer.set()
    assert (await patient).service_account_id == "stock-desk"
    assert platform.outer_count("POST", EXCHANGE) == 1


async def test_each_refused_credential_is_replaced_once_even_when_one_of_them_is_refused_late(
    platform: Platform, clock: Clock
) -> None:
    credentials = stock_desk(platform)
    first = await credentials.get()
    assert credentials.refused(first.psk_id)
    second = await credentials.get()
    # Another call hears only now that the first one was refused.
    assert credentials.refused(first.psk_id)
    assert await credentials.get() == second
    assert not credentials.refused(second.psk_id)
    clock.ahead = CREDENTIAL_TIMING.pause
    assert credentials.refused(second.psk_id)
    assert await credentials.get() not in (first, second)


async def test_nothing_that_is_printed_shows_the_token_or_the_secret(platform: Platform) -> None:
    credentials = stock_desk(platform)
    token = await credentials.get()
    printed = f"{token!r} {credentials!r} {vars(credentials)!r} {vars(_platform_token)!r}"
    assert platform.token not in printed
    assert token.psk.get_secret_value().decode() not in printed
