"""The tries of one call, and the reading of a Task through lost connections, as the platform sees them."""

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise

import pytest

from dualeai import DualeAIConnectionError, DualeAISDK, ErrorCode
from dualeai.context import TIMING
from tests.support.libraries import ROOT
from tests.support.live_task import TASKS, LiveTask, settled, until
from tests.support.platform import CUT, Answer, Cut, Handler, Platform, Received, Reply, problem
from tests.support.shared import OPENING, QUICK, SIGN_OF_LIFE, completed, delta, sdk_on

TASK = "order-1042"
READING = f"{TASKS}/{TASK}"
NO_LIBRARY = Reply(200, {"libraries": []})
OUTAGE = Reply(503, problem(503, "SERVICE_UNAVAILABLE", "Try again"))


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    async with sdk_on(platform) as one:
        yield one


def one_by_one(platform: Platform, answers: Sequence[Answer]) -> list[float]:
    """Give these answers to the next readings of the Libraries, and keep when each arrived. One too many fails."""
    left, arrived = list(answers), list[float]()

    def answer(_: Received) -> Answer:
        arrived.append(time.monotonic())
        return left.pop(0)

    platform.on("libraries", "GET", ROOT, answer)
    return arrived


def waits(arrived: Sequence[float]) -> list[timedelta]:
    return [timedelta(seconds=later - earlier) for earlier, later in pairwise(arrived)]


# One call


def test_the_limits_are_those_that_the_documentation_gives() -> None:
    # https://duale.ai/en/docs/sdk/limits: "5 failures in a row, 1 to 10 seconds apart", "10 seconds when it says
    # nothing", 30 seconds to start serving, 20 seconds to close, then 3 at most. Outside, each of them takes that long
    # to see.
    assert TIMING.attempts == 5
    assert (TIMING.first_wait, TIMING.last_wait) == (timedelta(seconds=1), timedelta(seconds=10))
    assert TIMING.crowded_wait == timedelta(seconds=10)
    assert TIMING.host.accept == timedelta(seconds=30)
    assert TIMING.close == timedelta(seconds=20)
    assert TIMING.host.receipts <= timedelta(seconds=3)


async def test_a_call_gives_up_after_its_last_try(platform: Platform) -> None:
    arrived = one_by_one(platform, [CUT] * 3)
    async with sdk_on(platform, replace(QUICK, attempts=3)) as sdk:
        with pytest.raises(DualeAIConnectionError) as lost:
            await sdk.libraries.list()
    assert (lost.value.retryable, len(arrived)) == (True, 3)


async def test_a_call_waits_longer_after_each_failure_up_to_the_longest_wait(platform: Platform) -> None:
    timing = replace(QUICK, attempts=6, first_wait=timedelta(seconds=0.05), last_wait=timedelta(seconds=0.4))
    arrived = one_by_one(platform, [OUTAGE] * 5 + [NO_LIBRARY])
    async with sdk_on(platform, timing) as sdk:
        await sdk.libraries.list()
    first, *_, last = waits(arrived)
    assert timing.first_wait <= first < timing.last_wait <= last < 2 * timing.last_wait


async def test_calls_that_failed_together_do_not_come_back_together(platform: Platform) -> None:
    timing = replace(QUICK, first_wait=timedelta(seconds=0.2), last_wait=timedelta(seconds=0.2))
    arrived = one_by_one(platform, [OUTAGE] * 40 + [NO_LIBRARY] * 40)
    async with sdk_on(platform, timing) as sdk:
        await asyncio.gather(*(sdk.libraries.list() for _ in range(40)))
    back = arrived[40:]
    # The random part goes up to the first wait. Forty of them all but never stay in one half of it.
    assert timedelta(seconds=max(back) - min(back)) > timing.first_wait / 2


async def test_a_call_that_nobody_answers_in_time_is_sent_again(platform: Platform) -> None:
    calls = 0

    async def slow(_: Received) -> Reply:
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.Event().wait()
        return NO_LIBRARY

    platform.on("libraries", "GET", ROOT, slow)
    async with sdk_on(platform, replace(QUICK, call=timedelta(seconds=1))) as sdk:
        assert await sdk.libraries.list() == ()
    assert calls == 2


async def test_a_call_waits_after_too_many_requests_even_when_the_answer_calls_them_final(platform: Platform) -> None:
    timing = replace(QUICK, crowded_wait=timedelta(seconds=0.1))
    final = Reply(429, problem(429, "RATE_LIMIT_EXCEEDED", "Slow down", retryable=False))
    arrived = one_by_one(platform, [Reply(429), final, NO_LIBRARY])
    async with sdk_on(platform, timing) as sdk:
        await sdk.libraries.list()
    assert min(waits(arrived)) >= timing.crowded_wait


async def test_a_call_waits_as_long_as_duale_ai_asks(platform: Platform, sdk: DualeAISDK) -> None:
    later = Reply(503, problem(503, "SERVICE_UNAVAILABLE", "Later", retry_after_seconds=1))
    arrived = one_by_one(platform, [later, NO_LIBRARY])
    await sdk.libraries.list()
    assert waits(arrived)[0] >= timedelta(seconds=1)


async def test_a_call_ends_at_once_when_the_wait_is_too_long_and_says_how_long(
    platform: Platform, sdk: DualeAISDK
) -> None:
    # The documentation says "Over 60 seconds".
    arrived = one_by_one(platform, [Reply(429, problem(429, "RATE_LIMIT_EXCEEDED", "Later", retry_after_seconds=61))])
    async with asyncio.timeout(10):
        with pytest.raises(DualeAIConnectionError, match="61 s") as crowded:
            await sdk.libraries.list()
    assert (crowded.value.code, crowded.value.retryable) == (ErrorCode.rate_limit_exceeded, True)
    assert len(arrived) == 1


async def test_a_call_ends_when_the_sdk_closes_and_announces_no_other_try(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    arrived = asyncio.Event()

    async def never(_: Received) -> Reply:
        arrived.set()
        await asyncio.Event().wait()
        return NO_LIBRARY

    platform.on("libraries", "GET", ROOT, never)
    caplog.set_level("DEBUG", "dualeai")
    async with sdk_on(platform) as sdk:
        calling = asyncio.create_task(settled(sdk.libraries.list()))
        await arrived.wait()
        # What the client said when it connected, before the close.
        caplog.clear()
    assert "The SDK was closed before this call ended" in str(await calling)
    assert caplog.records == []


async def test_a_call_between_two_tries_ends_when_the_sdk_closes(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", "dualeai")
    one_by_one(platform, [Reply(503, problem(503, "SERVICE_UNAVAILABLE", "Later", retry_after_seconds=60))])
    async with sdk_on(platform) as sdk:
        calling = asyncio.create_task(settled(sdk.libraries.list()))
        await until(lambda: "The SDK tries again." in caplog.text)
    async with asyncio.timeout(10):
        assert "The SDK was closed before this call ended" in str(await calling)


# The events of a Task


def readings(platform: Platform, *answers: Answer) -> None:
    """Give these answers to the readings of the Task. One too many fails the test."""
    left = list(answers)
    platform.on("http-bridge", "GET", READING, lambda _: left.pop(0))


async def open_after(*blocks: str) -> AsyncIterator[str | Cut]:
    """A stream that stays open after its last event, as the real one can."""
    for block in blocks:
        yield block
    await asyncio.Event().wait()


def continued_from(platform: Platform) -> list[str | None]:
    return [one.headers.get("last-event-id") for one in platform.received if one.path == READING]


async def test_the_reading_ends_with_the_task_even_when_the_stream_stays_open(
    platform: Platform, sdk: DualeAISDK
) -> None:
    readings(platform, open_after(OPENING, SIGN_OF_LIFE, completed(9)))
    assert await sdk.open_task(TASK).result() == "done"
    await until(lambda: platform.open_streams == 0)


async def test_a_result_that_came_is_not_lost_when_the_sdk_closes(platform: Platform) -> None:
    readings(platform, open_after(OPENING + delta(7, sequence=0) + completed(9)))
    async with sdk_on(platform) as sdk:
        texts = sdk.open_task(TASK).stream_text()
        # The result comes with this piece, and the end of its stream never does.
        assert await anext(texts) == "a"
    assert [text async for text in texts] == ["done"]


async def test_the_events_go_on_after_the_last_one_that_came_however_the_connection_is_lost(
    platform: Platform, sdk: DualeAISDK
) -> None:
    # The second block is an event of a later version: its number counts too.
    first, later = delta(7, sequence=0), "id: 8:1\nevent: later\ndata: not JSON\n\n"
    readings(platform, [OPENING, first, CUT], [OPENING, later], CUT, [OPENING, completed(9)])
    assert await sdk.open_task(TASK).result() == "done"
    assert continued_from(platform) == [None, "7:1", "8:1", "8:1"]


async def never(_: Received) -> Answer:
    await asyncio.Event().wait()
    return CUT


@pytest.mark.parametrize(
    ("answer", "silence", "sentence"),
    [
        (lambda _: [OPENING], 5, "The connection to Duale AI was lost."),
        (lambda _: open_after(OPENING), 0.5, "Duale AI did not answer within 0.5 s."),
        (never, 0.5, "Duale AI did not answer within 0.5 s."),
    ],
    ids=["ends", "stays open", "never answers"],
)
async def test_connections_that_bring_nothing_end_in_an_error(
    platform: Platform, answer: Handler, silence: float, sentence: str
) -> None:
    timing = replace(QUICK, attempts=3, silence=timedelta(seconds=silence))
    async with sdk_on(platform, timing) as sdk:
        # The access comes first, so that the short silence holds no more than the reading.
        LiveTask(platform, "order-0000").complete()
        await sdk.open_task("order-0000").result()
        platform.on("http-bridge", "GET", READING, answer)
        with pytest.raises(DualeAIConnectionError) as lost:
            await sdk.open_task(TASK).result()
    assert (lost.value.retryable, lost.value.task_id, len(continued_from(platform))) == (True, TASK, 3)
    assert str(lost.value) == sentence


async def test_any_number_of_cuts_is_no_failure_while_each_connection_brings_something(platform: Platform) -> None:
    alive = [[OPENING, SIGN_OF_LIFE], *([OPENING, delta(i, sequence=i)] for i in range(1, 8))]
    readings(platform, *alive, [completed(9)])
    async with sdk_on(platform, replace(QUICK, attempts=3)) as sdk:
        assert await sdk.open_task(TASK).result() == "done"


async def test_a_sign_of_life_ends_a_silence(platform: Platform) -> None:
    async def slow() -> AsyncIterator[str]:
        for _ in range(4):
            await asyncio.sleep(0.6)
            yield SIGN_OF_LIFE
        yield completed(9)

    # In all, more than the longest silence. A request too many fails the test.
    readings(platform, slow())
    async with sdk_on(platform, replace(QUICK, silence=timedelta(seconds=2))) as sdk:
        assert await sdk.open_task(TASK).result() == "done"
