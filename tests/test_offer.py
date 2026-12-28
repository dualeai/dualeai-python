"""How the declared functions are offered to the Tasks of the Agent."""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib.metadata import version

import pytest

from dualeai import BusinessError, DualeAIConnectionError, DualeAISDK
from dualeai.context import TIMING, Timing
from dualeai.models.bridge import AgentRegistrationMessage
from tests.support.live_task import TASKS, LiveTask, settled, until
from tests.support.platform import Answer, Platform, Reply, problem
from tests.support.shared import QUICK, sdk_on

REGISTRATION = "/v1/hpke/agent/registration"
BUSY = Reply(503, problem(503, "SERVICE_UNAVAILABLE", "Try again."))


@asynccontextmanager
async def offering(
    platform: Platform, *names: str, first: list[Answer] | None = None, timing: Timing = QUICK
) -> AsyncGenerator[DualeAISDK]:
    """An SDK that declares some functions. The first offers get these answers, and the platform takes the others."""
    answers = first or []
    platform.on("http-bridge", "POST", REGISTRATION, lambda _: answers.pop(0) if answers else Reply(202))
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    async with sdk_on(platform, timing) as sdk:
        for name in names:
            declare(sdk, name)
        yield sdk


def declare(sdk: DualeAISDK, name: str) -> None:
    sdk.tool(name=name, description="Return the units available.", timeout=timedelta(seconds=5))(lambda: 3)


def offers(platform: Platform) -> list[AgentRegistrationMessage]:
    """What Duale AI received, read by its own rules."""
    return [AgentRegistrationMessage.model_validate(one) for one in platform.bodies(REGISTRATION)]


def names_of(offer: AgentRegistrationMessage) -> list[str]:
    return [one.tool.name for one in offer.tools]


async def test_the_functions_are_offered_once_for_all_the_calls_at_the_same_time_and_again_when_one_is_added(
    platform: Platform,
) -> None:
    async with offering(platform, "lookup_stock") as sdk:
        await asyncio.gather(*(sdk.ask("Work.") for _ in range(3)))
        await sdk.ask("Work.")
        assert [names_of(one) for one in offers(platform)] == [["lookup_stock"]]

        declare(sdk, "book_truck")
        await sdk.ask("Work.")
    # The whole set, since one offer replaces the last one.
    first, second = offers(platform)
    assert names_of(second) == ["book_truck", "lookup_stock"]
    assert {str(first.agent_id), str(second.agent_id)} == {"stock-desk"}
    assert first.process_id == second.process_id
    assert first.config_hash != second.config_hash
    assert first.sdk_version == second.sdk_version == version("dualeai")
    assert abs(datetime.now(UTC) - second.time) < timedelta(minutes=1)
    assert first.manifest_publication_id != second.manifest_publication_id


async def test_a_function_added_while_the_others_are_being_offered_is_offered_before_the_task_leaves(
    platform: Platform,
) -> None:
    taken = asyncio.Event()

    async def slowly(_: object) -> Reply:
        await taken.wait()
        return Reply(202)

    async with offering(platform, "lookup_stock") as sdk:
        platform.on("http-bridge", "POST", REGISTRATION, slowly)
        first = asyncio.create_task(sdk.ask("Work."))
        await until(lambda: offers(platform))
        declare(sdk, "book_truck")
        second = asyncio.create_task(sdk.ask("Work."))
        taken.set()
        await asyncio.gather(first, second)
        assert names_of(offers(platform)[-1]) == ["book_truck", "lookup_stock"]


async def test_one_offer_keeps_its_id_when_it_is_sent_again(platform: Platform) -> None:
    async with offering(platform, "lookup_stock", first=[BUSY]) as sdk:
        await sdk.ask("Work.")
    lost, repeated = offers(platform)
    assert repeated == lost


async def test_a_refused_offer_gives_its_reason_to_every_caller_and_the_next_call_tries_again(
    platform: Platform,
) -> None:
    refusal = Reply(422, problem(422, "RESERVED_TOOL_NAME", "A Tool's name conflicts with a reserved name."))
    async with offering(platform, "lookup_stock", first=[refusal]) as sdk:
        errors = await asyncio.gather(sdk.ask("One."), sdk.ask("Two."), return_exceptions=True)
        for error in errors:
            assert isinstance(error, BusinessError)
            assert error.code == "RESERVED_TOOL_NAME"
        assert errors[0] is not errors[1]
        await sdk.ask("Work.")
        assert len(offers(platform)) == 2


async def test_only_duale_ai_says_that_a_program_declares_too_many_functions(platform: Platform) -> None:
    refusal = Reply(422, problem(422, "TOO_MANY_TOOLS", "The Tool set declares more Tools than one can publish."))
    async with offering(platform, first=[refusal]) as sdk:
        # One more than the schema of the offer takes.
        for number in range(4097):
            declare(sdk, f"look_{number}")
        error = await settled(sdk.ask("Work."))
    assert isinstance(error, BusinessError)
    assert error.code == "TOO_MANY_TOOLS"


visitor: ContextVar[str] = ContextVar("visitor", default="nobody")


class Diary(logging.Handler):
    """A log that says whose request each line serves, as the one of a web server does."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append((visitor.get(), record.getMessage()))


async def test_the_offer_that_every_call_shares_is_the_work_of_no_visitor(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "dualeai")
    diary = Diary()
    logging.getLogger("dualeai").addHandler(diary)
    try:
        async with offering(platform, "lookup_stock", first=[BUSY]) as sdk:
            visitor.set("alix")
            await sdk.ask("Work.", task_id="order-1042")
    finally:
        logging.getLogger("dualeai").removeHandler(diary)
    (whose_offer, retried), (whose_task, accepted) = diary.lines
    assert "The SDK tries again" in retried
    assert "order-1042 was accepted" in accepted
    assert (whose_offer, whose_task) == ("nobody", "alix")


async def test_a_caller_that_gives_up_does_not_end_the_offer_of_the_others(platform: Platform) -> None:
    taken = asyncio.Event()

    async def slowly(_: object) -> Reply:
        await taken.wait()
        return Reply(202)

    async with offering(platform, "lookup_stock") as sdk:
        platform.on("http-bridge", "POST", REGISTRATION, slowly)
        impatient, patient = asyncio.create_task(sdk.ask("One.")), asyncio.create_task(sdk.ask("Two."))
        await until(lambda: offers(platform))
        impatient.cancel()
        with pytest.raises(asyncio.CancelledError):
            await impatient
        taken.set()
        await patient
        assert len(offers(platform)) == 1


async def test_an_offer_that_is_too_old_is_made_again_before_the_next_task(platform: Platform) -> None:
    async with offering(platform, "lookup_stock", timing=replace(QUICK, offer=timedelta(milliseconds=1))) as sdk:
        await sdk.ask("Work.")
        await asyncio.sleep(0.002)
        await sdk.ask("Work.")
    posts = [one.path for one in platform.received if one.method == "POST"]
    first, second = (index for index, path in enumerate(posts) if path == TASKS)
    assert REGISTRATION in posts[first:second]
    # The fingerprint of the set, which did not change.
    assert len({one.config_hash for one in offers(platform)}) == 1


async def test_the_functions_are_offered_again_while_a_task_runs_through_a_failure_and_no_more_after_its_end(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    timing = replace(QUICK, offer=timedelta(milliseconds=100))
    answers: list[Answer] = [Reply(202), *[BUSY] * timing.attempts]
    live = LiveTask(platform, "order-1042")
    async with offering(platform, "lookup_stock", first=answers, timing=timing) as sdk:
        await sdk.ask("Work.", task_id="order-1042")

        def different() -> int:
            return len({one.manifest_publication_id for one in offers(platform)})

        # The first, the one that failed, and two after it.
        await until(lambda: different() >= 4)
        told = [one.getMessage() for one in caplog.records if "offered again" in one.getMessage()]
        assert len(told) == 1
        assert "Try again." in told[0]

        live.complete()
        await until(lambda: live.readers == 0)
        # One can be on its way.
        await asyncio.sleep(0.1)
        ended = different()
        # Three times as long as an offer holds.
        await asyncio.sleep(0.3)
        assert different() == ended


async def test_a_new_offer_is_taken_before_duale_ai_forgets_the_functions_even_at_its_last_try(
    platform: Platform,
) -> None:
    # Duale AI forgets them 240 seconds after the last offer that it took. The waits of the SDK, 200 times shorter.
    faster = 200
    timing = replace(
        QUICK,
        first_wait=TIMING.first_wait / faster,
        last_wait=TIMING.last_wait / faster,
        offer=TIMING.offer / faster,
    )
    answers: list[Answer] = [Reply(202), *[BUSY] * (timing.attempts - 1)]
    taken: list[float] = []

    def take(_: object) -> Answer:
        answer = answers.pop(0) if answers else Reply(202)
        if answer != BUSY:
            taken.append(time.monotonic())
        return answer

    async with offering(platform, "lookup_stock", timing=timing) as sdk:
        platform.on("http-bridge", "POST", REGISTRATION, take)
        LiveTask(platform, "order-1041").complete()
        await sdk.ask("Work.", task_id="order-1041")
        # The worst moment: this Task finds an offer that still holds, and still finds it so at its first look.
        await asyncio.sleep(timing.offer.total_seconds() * 0.4)
        live = LiveTask(platform, "order-1042")
        await sdk.ask("Work.", task_id="order-1042")
        await until(lambda: len(taken) == 2)
        live.complete()
    assert (taken[1] - taken[0]) * faster < 240


async def test_the_functions_are_not_offered_more_often_than_duale_ai_accepts(platform: Platform) -> None:
    # The waits of the SDK, 400 times shorter.
    faster = 400
    came: list[float] = []

    def noted(_: object) -> Reply:
        came.append(time.monotonic())
        return Reply(202)

    async with offering(platform, "lookup_stock", timing=replace(QUICK, offer=TIMING.offer / faster)) as sdk:
        platform.on("http-bridge", "POST", REGISTRATION, noted)
        live = LiveTask(platform, "order-1042")
        await sdk.ask("Work.", task_id="order-1042")
        await until(lambda: len(came) == 3)
        live.complete()
    # "12 in each 60-second window": https://duale.ai/en/docs/tools/limits
    assert (came[2] - came[0]) / 2 * faster > 60 / 12


async def test_an_offer_that_waits_ends_with_the_client(platform: Platform) -> None:
    async def never(_: object) -> Reply:
        await asyncio.Event().wait()
        return Reply(202)

    async with offering(platform, "lookup_stock") as sdk:
        platform.on("http-bridge", "POST", REGISTRATION, never)
        asked = asyncio.create_task(settled(sdk.ask("Work.", task_id="order-1042")))
        await until(lambda: offers(platform))
    error = await asked
    assert isinstance(error, DualeAIConnectionError)
    assert "closed" in str(error)
    assert error.task_id == "order-1042"
