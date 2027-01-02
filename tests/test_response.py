"""What a handle gives: the result, the status, the live text, and the stop."""

import asyncio
import copy
import gc
import traceback
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Literal

import pytest
from pydantic import BaseModel

from dualeai import (
    BusinessError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAIError,
    DualeAISDK,
    ResultValidationError,
    TaskFailedError,
    TaskLLMCost,
    TaskOutcome,
    TaskStopAccepted,
    TaskStoppedError,
)
from tests.support.live_task import LLM_COSTS, TASKS, LiveTask, status_path, until
from tests.support.platform import CUT, Platform, Reply, problem
from tests.support.shared import QUICK, completed, sdk_on

TASK = "order-1042"
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
FAILURE: dict[str, object] = {
    "type": "task.error",
    "data": problem(
        503,
        "LLM_CONFIG_UNAVAILABLE",
        "No configured model can process this request.",
        retryable=None,
        owner_action_required=True,
        trace_id=TRACE_ID,
    ),
}


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    async with sdk_on(platform) as one:
        yield one


@pytest.fixture
def live(platform: Platform) -> LiveTask:
    return LiveTask(platform, TASK)


# The result


async def test_a_text_comes_back_as_it_was_written_as_many_times_as_it_is_read(
    platform: Platform, sdk: DualeAISDK, live: LiveTask
) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    live.write("Hel").complete("Hello.")
    task = await sdk.ask("Say hello.", task_id=TASK)
    assert await task.result() == "Hello."
    assert await task.result() == "Hello."
    # Another process, or the same one after a restart.
    assert await sdk.open_task(TASK).result() == "Hello."


async def test_the_next_request_uses_the_connection_of_the_task_that_ended(platform: Platform, sdk: DualeAISDK) -> None:
    async def ends_behind() -> AsyncIterator[str]:
        yield completed(1, "Hello.")
        # The reader has the result before the end of the stream.
        for _ in range(20):
            await asyncio.sleep(0)

    platform.on("http-bridge", "GET", f"{TASKS}/{TASK}", lambda _: ends_behind())
    assert await sdk.open_task(TASK).result() == "Hello."
    opened = {one.port for one in platform.outer}
    for _ in range(3):
        assert await sdk.open_task(TASK).result() == "Hello."
    assert {one.port for one in platform.outer} == opened


async def test_a_result_longer_than_one_piece_of_the_encryption_comes_back_whole(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    text = "é" * 200_000
    live.complete(text)
    assert await sdk.open_task(TASK).result() == text


@dataclass
class Order:
    """A plain dataclass."""

    supplier: str
    total: Decimal
    day: date


async def test_a_type_gives_an_object_a_list_or_a_single_value(platform: Platform, sdk: DualeAISDK) -> None:
    LiveTask(platform, TASK).complete(None, {"supplier": "Acme", "total": "12.50", "day": "2026-12-28"})
    assert await sdk.open_task(TASK, result=Order).result() == Order("Acme", Decimal("12.50"), date(2026, 12, 28))
    LiveTask(platform, TASK).complete(None, {"value": ["Acme", "Globex"]})
    assert await sdk.open_task(TASK, result=list[str]).result() == ["Acme", "Globex"]
    LiveTask(platform, TASK).complete(None, {"value": False})
    assert await sdk.open_task(TASK, result=bool).result() is False


class Line(BaseModel):
    """One line of an order."""

    sku: Literal["sku-1"]


class Lines(BaseModel):
    """An order."""

    lines: list[Line]


async def test_a_result_of_another_type_is_kept_on_the_error_and_nothing_prints_it(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    result = {"lines": [{"sku": "private-value"}]}
    live.complete(None, result)
    with pytest.raises(ResultValidationError) as wrong:
        await sdk.open_task(TASK, result=Lines).result()
    error = wrong.value
    assert (error.task_id, error.retryable, error.result) == (TASK, False, result)
    assert [issue.path for issue in error.issues] == [("lines", 0, "sku")]
    printed = [str(error), repr(error), *traceback.format_exception(error)]
    assert "private-value" not in "".join(printed)
    assert "result.lines[0].sku" in str(error)


def assert_the_failure(error: BaseException) -> None:
    assert isinstance(error, TaskFailedError)
    assert (error.task_id, error.code, error.retryable) == (TASK, "LLM_CONFIG_UNAVAILABLE", False)
    assert error.problem_details is not None
    assert error.problem_details.owner_action_required is True
    assert error.trace_id == TRACE_ID
    assert str(error) == (
        "The Task order-1042 failed. No configured model can process this request. "
        f"(LLM_CONFIG_UNAVAILABLE, trace ID {TRACE_ID})"
    )


async def test_a_task_that_failed_or_stopped_raises_what_happened(platform: Platform, sdk: DualeAISDK) -> None:
    LiveTask(platform, TASK).send(FAILURE)
    with pytest.raises(TaskFailedError) as failed:
        await sdk.open_task(TASK).result()
    assert_the_failure(failed.value)

    LiveTask(platform, TASK).send({"type": "task.stopped", "cause": "stop_request", "reason": "Wrong supplier list"})
    with pytest.raises(TaskStoppedError) as stopped:
        await sdk.open_task(TASK).result()
    assert (stopped.value.task_id, stopped.value.cause) == (TASK, "stop_request")
    assert stopped.value.reason == "Wrong supplier list"


async def test_one_reader_that_leaves_ends_nothing_for_the_others(sdk: DualeAISDK, live: LiveTask) -> None:
    task = sdk.open_task(TASK)
    leaves, stays = asyncio.create_task(task.result()), asyncio.create_task(task.result())
    await until(lambda: live.readers == 2)
    leaves.cancel()
    await until(lambda: live.readers == 1)
    live.complete("Hello.")
    assert await stays == "Hello."


# The status of a Task

STARTED = datetime(2026, 12, 28, 9, 30, 0, 250_001, tzinfo=UTC)
ENDED = datetime(2026, 12, 28, 9, 32, tzinfo=UTC)
# A time can have microseconds, and any zone.
START, END = "2026-12-28T10:30:00.250001+01:00", "2026-12-28T09:32:00Z"


def recorded(
    status: str, code: str | None, started_at: str | None, ended_at: str | None, seconds: int | None, **more: object
) -> Reply:
    """What Duale AI answers at 09:33 about a Task that it has recorded."""
    times = {"started_at": started_at, "ended_at": ended_at, "task_time_seconds": seconds}
    return Reply(
        200, {"status": status, "public_error_code": code, **times, "observed_at": "2026-12-28T09:33:00Z", **more}
    )


def outcome_of(status: str, code: str | None, started_at: datetime | None, ended_at: datetime | None) -> TaskOutcome:
    return TaskOutcome(status=status, error_code=code, started_at=started_at, ended_at=ended_at)


STATUSES: dict[str, tuple[Reply, TaskOutcome]] = {
    "running": (recorded("running", None, START, None, 179), outcome_of("running", None, STARTED, None)),
    "completed": (recorded("completed", None, START, END, 119), outcome_of("completed", None, STARTED, ENDED)),
    "stopped": (recorded("stopped", None, START, END, 119), outcome_of("stopped", None, STARTED, ENDED)),
    "failed": (
        recorded("failed", "TASK_DEADLINE_EXCEEDED", START, END, 119),
        outcome_of("failed", "TASK_DEADLINE_EXCEEDED", STARTED, ENDED),
    ),
    "refused before its start": (
        recorded("failed", "BILLING_LIMIT_EXCEEDED", None, END, None),
        outcome_of("failed", "BILLING_LIMIT_EXCEEDED", None, ENDED),
    ),
    "no end recorded": (
        recorded("outcome_not_recorded", None, START, None, None),
        outcome_of("outcome_not_recorded", None, STARTED, None),
    ),
    "a word, a code and a field of a later version": (
        recorded("paused", "LATER_CODE", START, None, 179, later={"a": [1]}),
        outcome_of("paused", "LATER_CODE", STARTED, None),
    ),
}


@pytest.mark.parametrize(("answer", "expected"), STATUSES.values(), ids=STATUSES)
async def test_the_status_says_at_once_what_is_recorded(
    platform: Platform, sdk: DualeAISDK, answer: Reply, expected: TaskOutcome
) -> None:
    platform.on("analytics", "GET", status_path(TASK), lambda _: answer)
    outcome = await sdk.open_task(TASK).status()
    assert outcome is not None
    assert outcome == expected
    # They print as plain text, without the name of a class that the SDK does not export.
    assert repr((outcome.status, outcome.error_code)) == repr((expected.status, expected.error_code))
    assert len(platform.received) == 1


async def test_the_status_of_an_unknown_task_is_none_after_one_question_about_this_task(
    platform: Platform, sdk: DualeAISDK
) -> None:
    refusal = problem(404, "NOT_FOUND", "Nothing is recorded for this Task", retryable=False)
    platform.on("analytics", "GET", status_path(TASK), lambda _: Reply(404, refusal))
    # Just sent, waiting to start, or a wrong ID: nothing tells one from the other.
    assert await sdk.open_task(TASK).status() is None
    [asked] = platform.received
    assert (asked.path, asked.body) == (f"{status_path(TASK)}?tenant_id=acme-tenant", None)


@pytest.mark.parametrize(
    ("status", "code", "kind", "retryable"),
    [
        (503, "SERVICE_UNAVAILABLE", DualeAIConnectionError, True),
        (422, "VALIDATION_ERROR", BusinessError, False),
    ],
    ids=["a service that is down", "a refusal"],
)
async def test_any_other_answer_about_the_status_is_an_error_and_never_an_unknown_task(
    platform: Platform, sdk: DualeAISDK, *, status: int, code: str, kind: type[DualeAIError], retryable: bool
) -> None:
    platform.on("analytics", "GET", status_path(TASK), lambda _: Reply(status, problem(status, code, "Not now.")))
    with pytest.raises(DualeAIError) as wrong:
        await sdk.open_task(TASK).status()
    error = wrong.value
    assert (type(error), error.code, error.task_id, error.retryable) == (kind, code, TASK, retryable)


# The LLM cost of a Task

ASKED = {"agent_id": "stock-desk", "task_id": TASK}
"""How the request names this Task, and how the answer names it back."""


def cost_in(currency: str, amount: float, category: str = "work") -> dict[str, object]:
    """What Duale AI says of one currency."""
    one = {"category": category, "total_cost": amount, "total_tokens": 1_200}
    return {"currency": currency, "total_cost": amount, "categories": [one]}


def found(*costs: object, **more: object) -> Reply:
    """What Duale AI answers about the cost of a Task that started."""
    return Reply(200, {"tasks": [{"result": "found", "task": ASKED, "cost_by_currency": costs, **more}]})


async def test_the_cost_is_the_exact_amount_of_each_currency(platform: Platform, sdk: DualeAISDK) -> None:
    # A float holds neither 0.000015 nor 1250.62.
    answer = found(cost_in("EUR", 0.000015), cost_in("JPY", 93), cost_in("USD", 1250.62))
    platform.on("analytics", "POST", LLM_COSTS, lambda _: answer)
    assert await sdk.open_task(TASK).llm_cost() == TaskLLMCost(
        by_currency={"EUR": Decimal("0.000015"), "JPY": Decimal(93), "USD": Decimal("1250.62")}
    )


async def test_an_unknown_cost_is_an_empty_mapping_and_not_an_unknown_task(platform: Platform, sdk: DualeAISDK) -> None:
    platform.on("analytics", "POST", LLM_COSTS, lambda _: found())
    assert await sdk.open_task(TASK).llm_cost() == TaskLLMCost(by_currency={})


async def test_the_words_and_the_fields_of_a_later_version_do_not_hide_the_cost(
    platform: Platform, sdk: DualeAISDK
) -> None:
    answer = found({**cost_in("USD", 0.62, "a_later_category"), "later": 1}, later={"a": [1]})
    platform.on("analytics", "POST", LLM_COSTS, lambda _: answer)
    assert await sdk.open_task(TASK).llm_cost() == TaskLLMCost(by_currency={"USD": Decimal("0.62")})


async def test_the_cost_of_a_task_that_never_started_is_none_after_one_question_about_this_task(
    platform: Platform, sdk: DualeAISDK
) -> None:
    answer = Reply(200, {"tasks": [{"result": "not_found", "task": ASKED}]})
    platform.on("analytics", "POST", LLM_COSTS, lambda _: answer)
    assert await sdk.open_task(TASK).llm_cost() is None
    [asked] = platform.received
    assert (asked.path, asked.body) == (LLM_COSTS, {"tasks": [ASKED]})


async def test_a_task_whose_cost_is_refused_raises_an_auth_error_that_names_the_agent(
    platform: Platform, sdk: DualeAISDK
) -> None:
    forbidden = Reply(200, {"tasks": [{"result": "forbidden", "task": ASKED}]})
    platform.on("analytics", "POST", LLM_COSTS, lambda _: forbidden)
    with pytest.raises(DualeAIAuthError, match="Check the Agent") as raised:
        await sdk.open_task(TASK).llm_cost()
    error = raised.value
    assert (error.code, error.retryable, error.task_id) == ("AUTHORIZATION_FAILED", False, TASK)


async def test_an_installation_that_gives_no_cost_is_an_error_and_never_an_unknown_task(
    platform: Platform, sdk: DualeAISDK
) -> None:
    platform.on("analytics", "POST", LLM_COSTS, lambda _: Reply(404, problem(404, "NOT_FOUND", "Not Found")))
    with pytest.raises(BusinessError):
        await sdk.open_task(TASK).llm_cost()


# The live text


async def test_a_reader_of_the_text_gets_each_step_without_the_wait_of_a_page(platform: Platform) -> None:
    live = LiveTask(platform, TASK)
    # Longer than this test may take.
    async with sdk_on(platform, replace(QUICK, step=timedelta(minutes=1))) as sdk, asyncio.timeout(10):
        steps = sdk.open_task(TASK).stream_text()
        for piece, text in (("One", "One"), (", two", "One, two"), (", three", "One, two, three")):
            live.write(piece)
            assert await anext(steps) == text
        await steps.aclose()


async def test_each_step_is_the_whole_text_so_far_whatever_the_order_of_its_pieces(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    steps = sdk.open_task(TASK).stream_text()

    def piece(sequence: int, text: str, generation: int = 1) -> None:
        live.send({"type": "content.delta", "delta": text, "generation": generation, "sequence": sequence})

    piece(0, "Hel")
    assert await anext(steps) == "Hel"
    # The numbers of the pieces can have holes, and a piece can come after a later one.
    piece(4, "world")
    assert await anext(steps) == "Helworld"
    piece(2, "lo ")
    assert await anext(steps) == "Hello world"
    piece(9, "!")
    assert await anext(steps) == "Hello world!"

    # The model starts again: nothing of the first attempt may stay, nor come back.
    live.send({"type": "content.reset", "generation": 2})
    assert await anext(steps) == ""
    piece(10, "?", 1)
    piece(0, "Good", 2)
    assert await anext(steps) == "Good"
    piece(11, "?", 1)
    piece(1, " day", 2)
    assert await anext(steps) == "Good day"
    # The start of a third attempt can be lost: its first piece says enough.
    piece(1, "Bye", 3)
    assert await anext(steps) == "Bye"

    live.complete("Bye.")
    assert await anext(steps) == "Bye."
    with pytest.raises(StopAsyncIteration):
        await anext(steps)


async def test_the_last_step_is_the_final_text_once_even_when_nothing_came_before_it(
    platform: Platform, sdk: DualeAISDK
) -> None:
    LiveTask(platform, TASK).complete("Hello.")
    assert [step async for step in sdk.open_task(TASK).stream_text()] == ["Hello."]

    live = LiveTask(platform, TASK).write("Hello.")
    steps = sdk.open_task(TASK).stream_text()
    assert await anext(steps) == "Hello."
    live.complete("Hello.")
    with pytest.raises(StopAsyncIteration):
        await anext(steps)


async def test_a_long_text_that_is_there_already_does_not_come_back_piece_by_piece(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    pieces = [f"{number} " for number in range(2_000)]
    for piece in pieces:
        live.write(piece)
    live.complete("".join(pieces))
    steps = [step async for step in sdk.open_task(TASK).stream_text()]
    assert steps[-1] == "".join(pieces)
    assert len(steps) < len(pieces) / 10
    # Each step only adds to the one before.
    assert all(later.startswith(earlier) for earlier, later in pairwise(steps))


async def test_the_loop_raises_as_result_does_when_the_task_fails_after_some_text(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    steps = sdk.open_task(TASK).stream_text()
    live.write("Hel")
    assert await anext(steps) == "Hel"
    live.send(FAILURE)
    with pytest.raises(TaskFailedError) as failed:
        await anext(steps)
    assert_the_failure(failed.value)


async def test_a_lost_connection_raises_after_some_text_and_never_looks_like_the_end(
    platform: Platform, live: LiveTask
) -> None:
    async with sdk_on(platform, replace(QUICK, attempts=2)) as sdk:
        steps = sdk.open_task(TASK).stream_text()
        live.write("Hel")
        assert await anext(steps) == "Hel"
        live.instead += [CUT] * 10
        live.lose()
        with pytest.raises(DualeAIConnectionError) as lost:
            await anext(steps)
        assert (lost.value.task_id, lost.value.retryable) == (TASK, True)


async def test_whoever_leaves_the_loop_leaves_the_task_which_goes_on(
    platform: Platform, sdk: DualeAISDK, live: LiveTask
) -> None:
    live.write("Hel")
    async for step in sdk.open_task(TASK).stream_text():
        assert step == "Hel"
        break
    await until(lambda: live.readers == 0)
    # This call leaves after everything that the SDK sent before.
    with pytest.raises(BusinessError):
        await sdk.libraries.list()
    assert [(one.method, one.path) for one in platform.received][:-1] == [("GET", f"{TASKS}/{TASK}")]


async def test_whoever_leaves_the_loop_after_the_failure_hears_nothing_of_it(
    sdk: DualeAISDK, live: LiveTask, caplog: pytest.LogCaptureFixture
) -> None:
    steps = sdk.open_task(TASK).stream_text()
    live.write("Hel")
    assert await anext(steps) == "Hel"
    live.instead.append(Reply(403, problem(403, "AUTHORIZATION_FAILED", "No")))
    live.lose()
    await until(lambda: not [one for one in asyncio.all_tasks() if "reading Task" in one.get_name()])
    await steps.aclose()
    gc.collect()
    assert not caplog.records


async def test_a_task_that_gives_data_has_no_text_to_stream(platform: Platform, sdk: DualeAISDK) -> None:
    with pytest.raises(TypeError, match=r"call result\(\)"):
        sdk.open_task(TASK, result=Order).stream_text()
    assert not platform.outer


# The stop


async def test_stop_sends_the_reason_and_says_when_duale_ai_took_it(platform: Platform, sdk: DualeAISDK) -> None:
    answers = iter([CUT, Reply(202, {"task_id": TASK, "accepted_at": "2026-12-27T09:31:02.5Z", "new": 1})])
    platform.on("http-bridge", "POST", f"{TASKS}/{TASK}/stop", lambda _: next(answers))
    accepted = await sdk.open_task(TASK).stop("Wrong supplier list")
    assert accepted == TaskStopAccepted(task_id=TASK, accepted_at=datetime(2026, 12, 27, 9, 31, 2, 500_000, tzinfo=UTC))
    assert platform.bodies(f"{TASKS}/{TASK}/stop") == [{"reason": "Wrong supplier list"}] * 2


@pytest.mark.parametrize("reason", ["", "private " * 63, 5])
async def test_a_wrong_reason_is_refused_before_it_leaves(platform: Platform, sdk: DualeAISDK, reason: object) -> None:
    with pytest.raises((ValueError, TypeError), match='"reason" is refused') as wrong:
        await sdk.open_task(TASK).stop(reason)  # ty: ignore[invalid-argument-type] -- the fault itself
    assert "private" not in str(wrong.value)
    assert not platform.outer


async def test_a_handle_can_be_copied_and_prints_what_opens_it_again(sdk: DualeAISDK) -> None:
    task = sdk.open_task(TASK, result=Order)
    assert repr(copy.copy(task)) == f"{task}" == "sdk.open_task('order-1042')"
