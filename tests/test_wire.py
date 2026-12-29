"""An answer of Duale AI is read openly: what a later version adds never breaks an installed one."""

import json
import traceback
from collections.abc import AsyncIterator

import pytest

from dualeai import DualeAIConnectionError, DualeAIError, DualeAISDK, TaskFailedError, TaskStoppedError
from tests.support.live_task import TASKS, LiveTask
from tests.support.platform import Platform
from tests.support.shared import sdk_on

TASK = "order-1042"
TIME = "2026-12-28T09:30:00.123456Z"
SECRET = "the text of a customer"


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    async with sdk_on(platform) as one:
        yield one


async def end_of(platform: Platform, sdk: DualeAISDK, event: dict[str, object]) -> DualeAIError:
    """Give the error of a Task whose last event is this one."""
    LiveTask(platform, TASK).send(event)
    with pytest.raises(DualeAIError) as caught:
        await sdk.open_task(TASK).result()
    return caught.value


async def test_an_unknown_field_is_skipped_at_any_depth(platform: Platform, sdk: DualeAISDK) -> None:
    error = {"message": "m", "details": "d", "field": None, "later": True}
    problem = {"title": "Conflict", "status": 409, "detail": "Busy", "error_code": "CONFLICT", "errors": [error]}
    failed = await end_of(platform, sdk, {"type": "task.error", "later": {"a": [1]}, "data": {**problem, "later": 1}})
    assert isinstance(failed, TaskFailedError)
    assert failed.problem_details is not None
    assert (failed.code, [one.message for one in failed.problem_details.errors]) == ("CONFLICT", ["m"])


async def test_a_new_word_of_a_closed_list_is_kept_beside_the_known_ones(platform: Platform, sdk: DualeAISDK) -> None:
    stopped = await end_of(
        platform, sdk, {"type": "task.stopped", "cause": "administrator", "reason": "Closed", "later": 1}
    )
    assert isinstance(stopped, TaskStoppedError)
    assert stopped.cause == "administrator"
    problem = {"title": "t", "status": 500, "detail": "d", "error_code": "NEW_CODE", "error_category": "network"}
    failed = await end_of(platform, sdk, {"type": "task.error", "data": problem})
    assert failed.problem_details is not None
    assert (failed.code, failed.problem_details.error_category) == ("NEW_CODE", "network")


async def test_the_result_of_a_customer_comes_back_whole(platform: Platform, sdk: DualeAISDK) -> None:
    text = '{"later":null,"type":"x","avogadro":6.02214076e23,"rows":[{"id":12345678901234567890}],"__proto__":{"a":1}}'
    result = {"completion": None, "validated_data": json.loads(text), "later": 1}
    LiveTask(platform, TASK).send({"type": "task.completed", "result": result, "later": 1})
    assert await sdk.open_task(TASK, result={"type": "object"}).result() == json.loads(text)


@pytest.mark.parametrize(
    ("name", "answer", "place"),
    [
        ("task.stopped", {"cause": 7, "reason": "Closed"}, "task.stopped.cause"),
        ("task.stopped", {"type": "task.ended", "cause": "stop_request", "reason": SECRET}, "task.stopped.type"),
        ("task.completed", {"timestamp": SECRET, "result": {"completion": SECRET}}, "task.completed.timestamp"),
        ("task.completed", {"result": {"completion": {"a": SECRET}}, "later": 1}, "task.completed.result.completion"),
        ("task.completed", {}, "task.completed.result"),
        ("task.completed", None, "task.completed is not JSON"),
        # Python alone writes it, and no other reader takes it.
        ("task.completed", {"result": {"validated_data": float("nan")}}, "task.completed is not JSON"),
    ],
)
async def test_a_wrong_answer_is_refused_for_good_with_the_place_and_never_the_value(
    platform: Platform, sdk: DualeAISDK, name: str, answer: dict[str, object] | None, place: str
) -> None:
    data = "" if answer is None else f"data: {json.dumps({'type': name, 'timestamp': TIME, **answer})}\n"
    last = f"event: {name}\n{data}\n"
    platform.on("http-bridge", "GET", f"{TASKS}/{TASK}", lambda _: [last])
    with pytest.raises(DualeAIConnectionError) as caught:
        await sdk.open_task(TASK).result()
    assert f"cannot read: {place}" in str(caught.value)
    assert not caught.value.retryable
    assert SECRET not in "".join(traceback.format_exception(caught.value))
