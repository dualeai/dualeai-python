"""`create_mock_sdk()`: what a customer writes runs on it as it runs on Duale AI."""

import asyncio
import errno
import gc
import io
import json
import re
import socket
from collections.abc import Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, TypeAlias
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import BaseModel, ConfigDict, Field, JsonValue, computed_field
from typing_extensions import TypedDict

from dualeai import (
    BusinessError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAIError,
    DualeAISDK,
    FileData,
    LibraryUploadError,
    ResultValidationError,
    TaskFailedError,
    TaskLLMCost,
    TaskOutcome,
    TaskParticipant,
    TaskStoppedError,
    ToolContext,
    TryAnotherHost,
)
from dualeai.sdk import connected_sdk
from dualeai.testing import MockFile, MockTask, create_mock_sdk
from tests.support.agent import PlayedAgent
from tests.support.live_task import LLM_COSTS, LiveTask, status_path, until
from tests.support.platform import Platform, Reply, problem
from tests.support.shared import QUICK, sdk_on

UNKNOWN_LIBRARY = "01935b8a-7fb0-7b6b-93f7-0123456789ab"

Agent: TypeAlias = Callable[[MockTask], object]


class Shipping(BaseModel):
    """The type of the result that the Task must give."""

    can_ship: bool
    reason: str


def declare(sdk: DualeAISDK, count: Callable[[str], object]) -> None:
    """Declare the functions of the tests, as a customer does it for a live client and for a mock."""

    @sdk.tool(description="Return the units available for one product.", timeout=timedelta(minutes=1))
    def lookup_stock(sku: str) -> object:
        return count(sku)


async def result_of(agent: Agent) -> str:
    """The result of one Task that asks for text."""
    async with create_mock_sdk(agent) as sdk:
        return await (await sdk.ask("Work.")).result()


# The mock and the platform


def facts(error: DualeAIError) -> dict[str, object]:
    """All that an error tells, except the status of a failed Task: the mock always says 500."""
    seen = {"kind": type(error), "text": str(error), **vars(error)}
    if isinstance(error, TaskFailedError) and error.problem_details is not None:
        seen["problem_details"] = replace(error.problem_details, status=0)
    return seen


async def scenario(given: DualeAISDK) -> list[object]:
    """What a customer writes. Gives each value and each error that it met."""
    seen: list[object] = []

    async def meet(work: Callable[[], object]) -> None:
        with pytest.raises(DualeAIError) as error:
            await work()  # ty: ignore[invalid-await] -- every caller below gives a coroutine
        seen.append(facts(error.value))

    async with given as sdk:

        def count(sku: str) -> dict[str, object]:
            if sku != "sku-1":
                raise LookupError(f"{sku} is not sold")
            return {"available": 8, "counted": date(2026, 12, 28)}

        declare(sdk, count)
        ship = await sdk.ask("Can we ship 12 units of sku-1?", task_id="order-1042", result=Shipping)
        seen.append(await ship.result())
        outcome = await ship.status()
        assert outcome is not None
        seen += [(outcome.status, outcome.error_code), await ship.llm_cost()]
        unsold = await sdk.ask("Can we ship 3 units of sku-9?", task_id="order-1043")
        seen.append(await unsold.result())

        broke = await sdk.ask("Can we ship 4?", task_id="order-1044")
        await meet(broke.result)
        wrong = await sdk.ask("Can we ship 5?", task_id="order-1045", result=Shipping)
        await meet(wrong.result)
        late = await sdk.ask("Can we ship 6?", task_id="order-1046")
        await late.stop("Wrong list")
        await meet(late.result)
        await meet(lambda: sdk.libraries.get(UNKNOWN_LIBRARY))
    return seen


async def played(task: MockTask) -> object:
    """The Agent of `scenario()`, on the mock."""
    if task.task_id == "order-1042":
        stock = await task.call_tool("lookup_stock", {"sku": "sku-1"})
        assert stock == {"available": 8, "counted": "2026-12-28"}
        task.add_llm_cost("USD", Decimal("0.42"))
        return Shipping(can_ship=False, reason="8 left")
    if task.task_id == "order-1043":
        with pytest.raises(RuntimeError) as error:
            await task.call_tool("lookup_stock", {"sku": "sku-9"})
        return str(error.value)
    if task.task_id == "order-1044":
        task.fail("BILLING_LIMIT_EXCEEDED")
    if task.task_id == "order-1045":
        return {"can_ship": "perhaps"}
    return await asyncio.Event().wait()


OUTCOME = {
    "status": "completed",
    "public_error_code": None,
    "started_at": "2026-12-28T09:30:00Z",
    "ended_at": "2026-12-28T09:32:00Z",
    "task_time_seconds": 120,
    "observed_at": "2026-12-28T09:33:00Z",
}
COSTS = {
    "tasks": [
        {
            "result": "found",
            "task": {"agent_id": "stock-desk", "task_id": "order-1042"},
            "cost_by_currency": [{"currency": "USD", "total_cost": 0.42, "categories": []}],
        }
    ]
}


class OnThePlatform(PlayedAgent):
    """The same Agent, on the platform of the tests, with the words of Duale AI."""

    async def play(self, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        if body["task_id"] == "order-1042":
            stock = await self.call(task, "lookup_stock", {"sku": "sku-1"})
            assert stock == {"available": 8, "counted": "2026-12-28"}
            task.complete(None, {"can_ship": False, "reason": "8 left"})
        elif body["task_id"] == "order-1043":
            task.complete(str(await self.call(task, "lookup_stock", {"sku": "sku-9"})))
        elif body["task_id"] == "order-1044":
            words = (
                "Duale AI did not start the Task because the prepaid wallet had an insufficient balance. Reload the "
                "wallet, and a new Task with the same request can start."
            )
            refusal = problem(429, "BILLING_LIMIT_EXCEEDED", words, retryable=False)
            task.send({"type": "task.error", "data": {**refusal, "title": "Insufficient Balance"}})
        elif body["task_id"] == "order-1045":
            task.complete(None, {"can_ship": "perhaps"})
        else:
            await until(lambda: self.stopped)
            task.send({"type": "task.stopped", "cause": "stop_request", "reason": "Wrong list"})


async def test_the_mock_and_the_platform_give_the_same_values_and_the_same_errors(
    platform: Platform,
) -> None:
    agent = OnThePlatform(platform)
    unknown = {**problem(404, "NOT_FOUND", "Library not found"), "title": "Not Found"}
    platform.on("libraries", "GET", re.compile(UNKNOWN_LIBRARY), lambda _: Reply(404, unknown))
    platform.on("analytics", "GET", status_path("order-1042"), lambda _: Reply(200, OUTCOME))
    platform.on("analytics", "POST", LLM_COSTS, lambda _: Reply(200, COSTS))
    on_the_platform = await scenario(sdk_on(platform))
    agent.end()
    on_the_mock = await scenario(create_mock_sdk(played))
    assert on_the_mock == on_the_platform

    shipping, outcome, cost, unsold, *errors = on_the_mock
    assert shipping == Shipping(can_ship=False, reason="8 left")
    assert outcome == ("completed", None)
    assert cost == TaskLLMCost(by_currency={"USD": Decimal("0.42")})
    assert unsold == "LookupError: sku-9 is not sold"
    assert [error["kind"] for error in errors if isinstance(error, dict)] == [
        TaskFailedError,
        ResultValidationError,
        TaskStoppedError,
        BusinessError,
    ]


async def test_a_lost_connection_gives_the_errors_of_a_real_one() -> None:
    async def lose(sdk: DualeAISDK, endpoint: str) -> list[object]:
        seen: list[object] = []
        for work in (lambda: sdk.ask("Work.", task_id="order-1042"), sdk.open_task("order-1042").result):
            with pytest.raises(DualeAIConnectionError) as error:
                await work()
            error.value.args = (str(error.value).replace(endpoint, "https://…"),)
            seen.append(facts(error.value))
        return seen

    # Nothing listens there, once this has chosen a free port.
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        endpoint = f"https://127.0.0.1:{free.getsockname()[1]}"
    async with connected_sdk(
        token="dualeai_x",
        agent_id=...,
        endpoint=endpoint,
        trusted_roots_file=...,
        max_concurrent_tools=1,
        timing=QUICK,
    ) as real:
        lost_for_real = await lose(real, endpoint)
    async with create_mock_sdk(lambda task: task.disconnect()) as mock:
        await mock.ask("Lose it.")
        assert await lose(mock, "https://mock.invalid") == lost_for_real


# What the function returns


@dataclass
class Offer:
    """A plain dataclass."""

    supplier: str
    day: date


class Money(BaseModel):
    """Has a field with the name that the SDK uses for what is no object."""

    value: int
    currency: str


class Strict(BaseModel):
    """Refuses what it does not name, and names a field otherwise in JSON than in Python."""

    model_config = ConfigDict(extra="forbid")

    unit_price: int = Field(alias="unitPrice")

    @computed_field
    @property
    def with_tax(self) -> int:
        """What the model never writes."""
        return self.unit_price * 2


class Only(BaseModel):
    """Has that one field, and is as strict as what the SDK writes."""

    model_config = ConfigDict(extra="forbid")

    value: int


class Row(TypedDict):
    """A plain dict, for the type checker."""

    sku: str


ONLY = {"type": "object", "properties": {"value": {"type": "integer"}}, "additionalProperties": False}
OBJECT = {"type": "object", "properties": {"supplier": {"type": "string"}}, "required": ["supplier"]}
RIGHT: list[tuple[object, object, object]] = [
    (None, "Five questions.", "Five questions."),
    ("markdown", "# Five", "# Five"),
    (Shipping, Shipping(can_ship=True, reason="8 left"), Shipping(can_ship=True, reason="8 left")),
    (Shipping, {"can_ship": True, "reason": "8 left"}, Shipping(can_ship=True, reason="8 left")),
    (Strict, Strict(unitPrice=3), Strict(unitPrice=3)),
    (Offer, Offer("B", date(2026, 12, 28)), Offer("B", date(2026, 12, 28))),
    (list[Offer], [Offer("B", date(2026, 12, 28))], [Offer("B", date(2026, 12, 28))]),
    (Row, {"sku": "sku-1"}, {"sku": "sku-1"}),
    (Money | None, Money(value=3, currency="EUR"), Money(value=3, currency="EUR")),
    (Money | None, None, None),
    (Only, Only(value=3), Only(value=3)),
    (Only | None, Only(value=3), Only(value=3)),
    (ONLY, {"value": 3}, {"value": 3}),
    (dict[str, int], {"value": 3}, {"value": 3}),
    (set[int], {1, 2}, {1, 2}),
    (int, 2**60, 2**60),
    (Annotated[str, Field(pattern="^[A-C]$")], "B", "B"),
    (datetime, datetime(2026, 12, 28, tzinfo=UTC), datetime(2026, 12, 28, tzinfo=UTC)),
    (OBJECT, {"supplier": "B"}, {"supplier": "B"}),
    ({"type": "array", "items": {"type": "string"}}, ("A", "B"), ["A", "B"]),
    ({"anyOf": [OBJECT, {"type": "null"}]}, {"supplier": "B"}, {"supplier": "B"}),
]


@pytest.mark.parametrize(("form", "returned", "value"), RIGHT)
async def test_the_function_returns_the_type_of_the_request_or_what_json_makes_of_it(
    form: object, returned: object, value: object
) -> None:
    async with create_mock_sdk(lambda _: returned) as sdk:
        task = await sdk.ask("Work.", result=form)  # ty: ignore[invalid-type-form] -- every form
        given = await task.result()
        assert given == value
        assert type(given) is type(value)


NOTHING = "The function of create_mock_sdk() returned nothing: return the result."
WRONG: list[tuple[object, object, str]] = [
    (None, None, NOTHING),
    (Shipping, None, NOTHING),
    (list[str], None, NOTHING),
    (Only, None, NOTHING),
    (None, {"can_ship": True}, 'return a str, or give the request a type in "result".'),
    ("json", 7, 'return a str, or give the request a type in "result".'),
    (Shipping, object(), "returned what JSON cannot hold: Unable to serialize unknown type: <class 'object'>."),
    (float, float("nan"), "returned what JSON cannot hold: Out of range float values are not JSON compliant"),
]


@pytest.mark.parametrize(("form", "returned", "says"), WRONG)
async def test_a_return_that_can_never_be_a_result_says_what_to_correct(
    form: object, returned: object, says: str
) -> None:
    async with create_mock_sdk(lambda _: returned) as sdk:
        task = await sdk.ask("Work.", result=form)  # ty: ignore[invalid-type-form] -- every form
        with pytest.raises(TypeError) as wrong:
            await task.result()
    assert says in str(wrong.value)


async def test_a_return_of_another_type_meets_the_check_of_the_result() -> None:
    wrong: list[tuple[type[BaseModel], object]] = [
        (Shipping, "seven"),
        (Shipping, {"can_ship": True, "raison": "8 left"}),
        (Only, 3),
    ]
    for form, returned in wrong:
        async with create_mock_sdk(lambda _, returned=returned: returned) as sdk:
            with pytest.raises(ResultValidationError):
                await (await sdk.ask("Work.", result=form)).result()


# What the function receives


async def test_the_function_receives_what_the_request_says(tmp_path: Path) -> None:
    (tmp_path / "2026.txt").write_text("Clause 1")
    agent = Mock(return_value="Read.")
    async with create_mock_sdk(agent) as sdk:
        task = await sdk.ask(
            "Which clauses changed?",
            task_id="contract-1",
            files=[(tmp_path / "2026.txt", "Proposed contract"), FileData(b"Clause 2", "2025.txt")],
        )
        assert await task.result() == "Read."
    [seen] = agent.call_args.args
    assert isinstance(seen, MockTask)
    assert (seen.task_id, seen.parent_task_id, seen.objective) == ("contract-1", None, "Which clauses changed?")
    assert seen.files == (
        MockFile(filename="2026.txt", description="Proposed contract"),
        MockFile(filename="2025.txt", description=""),
    )


async def test_an_async_function_is_awaited_whoever_made_it() -> None:
    assert await result_of(AsyncMock(return_value="Done.")) == "Done."


async def test_next_names_the_earlier_task_and_keeps_its_type_of_result_and_its_live_text() -> None:
    answers = asyncio.Event()

    async def agent(task: MockTask) -> object:
        if task.parent_task_id is None:
            return Shipping(can_ship=False, reason="8 left")
        if task.parent_task_id == "order-1042":
            return Shipping(can_ship=True, reason=f"after {task.parent_task_id}")
        task.write("Hel")
        if task.parent_task_id == "greeting-1":
            await answers.wait()
        return "Hello!"

    async with create_mock_sdk(agent) as sdk:
        first = await sdk.ask("Can we ship 12?", task_id="order-1042", result=Shipping)
        assert (await first.result()).can_ship is False
        second = await first.next("And 3?", task_id="order-1042-b")
        assert await second.result() == Shipping(can_ship=True, reason="after order-1042")
        # The same with only the ID of the earlier Task.
        reopened = await sdk.open_task("order-1042").next("And 3?")
        assert json.loads(await reopened.result()) == {"can_ship": True, "reason": "after order-1042"}

        greeting = await second.next("Greet.", task_id="greeting-1", result="text", streaming=True)
        assert await greeting.result() == "Hello!"
        async with aclosing((await greeting.next("Again.")).stream_text()) as texts:
            assert await anext(texts) == "Hel"
            answers.set()


async def test_live_text_comes_whole_at_each_step_then_the_final_text() -> None:
    read = asyncio.Event()

    async def agent(task: MockTask) -> str:
        task.write("Hel")
        await read.wait()
        task.write("lo")
        return "Hello!"

    steps = []
    async with create_mock_sdk(agent) as sdk:
        async for text in (await sdk.ask("Greet.", streaming=True)).stream_text():
            steps.append(text)
            read.set()
    assert (steps[0], steps[-1]) == ("Hel", "Hello!")
    assert set(steps) <= {"Hel", "Hello", "Hello!"}


async def test_live_text_goes_nowhere_when_the_request_does_not_ask_for_it() -> None:
    answers = asyncio.Event()

    async def agent(task: MockTask) -> str:
        task.write("Hel")
        await answers.wait()
        return "Hello!"

    async with create_mock_sdk(agent) as sdk:

        async def first_text(*, streaming: bool) -> str:
            async with aclosing((await sdk.ask("Greet.", streaming=streaming)).stream_text()) as texts:
                return await anext(texts)

        # Both go at the same pace: what reaches the silent one would have reached it before the live one.
        silent = asyncio.create_task(first_text(streaming=False))
        assert await first_text(streaming=True) == "Hel"
        answers.set()
        assert await silent == "Hello!"


# How the function ends the Task


async def test_the_function_fails_the_task_with_a_code_of_duale_ai() -> None:
    for code, retryable in {"BILLING_LIMIT_EXCEEDED": False, "LLM_PROVIDERS_UNAVAILABLE": True}.items():
        with pytest.raises(TaskFailedError) as error:
            await result_of(lambda task, code=code: task.fail(code))
        assert (error.value.code, error.value.retryable) == (code, retryable)


async def test_the_function_stops_the_task_with_a_cause_and_a_reason() -> None:
    with pytest.raises(TaskStoppedError) as error:
        await result_of(lambda task: task.stop("wallet_empty", "The wallet is empty"))
    assert (error.value.cause, error.value.reason) == ("wallet_empty", "The wallet is empty")


async def test_the_status_says_that_a_task_runs_then_how_it_ended() -> None:
    answers = asyncio.Event()

    async def agent(_: MockTask) -> str:
        await answers.wait()
        return "Done."

    async with create_mock_sdk(agent) as sdk:
        before = datetime.now(UTC)
        task = await sdk.ask("Work.")
        runs = await task.status()
        assert runs is not None
        assert runs.started_at is not None
        assert before <= runs.started_at <= datetime.now(UTC)
        assert runs == TaskOutcome(status="running", error_code=None, started_at=runs.started_at, ended_at=None)

        answers.set()
        await task.result()
        ended = await task.status()
        assert ended is not None
        assert ended.ended_at is not None
        assert runs.started_at <= ended.ended_at <= datetime.now(UTC)
        assert ended == replace(runs, status="completed", ended_at=ended.ended_at)


async def test_the_status_says_why_a_task_failed_and_nothing_of_why_it_stopped() -> None:
    ends: list[tuple[Agent, tuple[str, str | None]]] = [
        (lambda task: task.fail("TASK_DEADLINE_EXCEEDED"), ("failed", "TASK_DEADLINE_EXCEEDED")),
        (lambda task: task.stop("wallet_empty", "The wallet is empty"), ("stopped", None)),
    ]
    for agent, end in ends:
        async with create_mock_sdk(agent) as sdk:
            outcome = await (await sdk.ask("Work.")).status()
        assert outcome is not None
        assert (outcome.status, outcome.error_code) == end
        assert outcome.started_at is not None
        assert outcome.ended_at is not None


async def test_a_task_that_was_refused_before_it_started_has_a_status_without_a_start_and_no_cost() -> None:
    async with create_mock_sdk(lambda task: task.fail(task.objective)) as sdk:
        refused = {
            "BILLING_LIMIT_EXCEEDED": await sdk.ask("BILLING_LIMIT_EXCEEDED"),
            "PARENT_TASK_NOT_FOUND": await sdk.ask("PARENT_TASK_NOT_FOUND"),
            # Nobody asked for the Task that this one continues.
            "PARENT_TASK_UNAVAILABLE": await sdk.open_task("order-1042").next("And then?"),
        }
        for code, task in refused.items():
            outcome = await task.status()
            assert outcome is not None
            assert outcome.ended_at is not None
            assert outcome == TaskOutcome(status="failed", error_code=code, started_at=None, ended_at=outcome.ended_at)
            assert await task.llm_cost() is None


async def test_a_task_that_nobody_asked_for_has_no_status_and_no_cost() -> None:
    async with create_mock_sdk(lambda _: "Done.") as sdk:
        await sdk.ask("Work.", task_id="order-1042")
        unknown = sdk.open_task("order-1043")
        assert (await unknown.status(), await unknown.llm_cost()) == (None, None)


async def test_the_cost_adds_what_the_function_gives_in_each_currency_also_after_the_end_of_the_task() -> None:
    played = []

    def agent(task: MockTask) -> None:
        played.append(task)
        task.add_llm_cost("USD", Decimal("0.1"))
        task.add_llm_cost("EUR", Decimal("0.000104"))
        # Duale AI counts whole millionths, and this rounds to none.
        task.add_llm_cost("EUR", Decimal("0.0000004"))
        task.add_llm_cost("USD", Decimal("0.2"))
        task.fail("TASK_DEADLINE_EXCEEDED")

    async with create_mock_sdk(agent) as sdk:
        task = await sdk.ask("Work.")
        with pytest.raises(TaskFailedError):
            await task.result()
        costs = {"EUR": Decimal("0.000104"), "USD": Decimal("0.3")}
        assert await task.llm_cost() == TaskLLMCost(by_currency=costs)
        # The memory of the Agent learns from it.
        played[0].add_llm_cost("USD", Decimal("0.05"))
        grown = await task.llm_cost()
        assert grown is not None
        # Duale AI gives the currencies in alphabetical order.
        assert [*grown.by_currency.items()] == [("EUR", Decimal("0.000104")), ("USD", Decimal("0.35"))]


async def test_a_declared_function_reads_the_status_and_the_cost_of_the_task_that_waits_for_it() -> None:
    async def agent(task: MockTask) -> object:
        task.add_llm_cost("USD", Decimal("0.42"))
        return await task.call_tool("bill", {})

    async with create_mock_sdk(agent) as sdk:

        @sdk.tool(description="Bill the work so far.", timeout=timedelta(minutes=1))
        async def bill(ctx: ToolContext) -> str:
            task = sdk.open_task(ctx.task_id)
            outcome, cost = await task.status(), await task.llm_cost()
            assert outcome is not None
            assert cost is not None
            return f"{outcome.status}: {cost.by_currency['USD']}"

        assert await (await sdk.ask("Work.")).result() == "running: 0.42"


async def test_the_task_that_continues_another_has_a_cost_of_its_own_and_none_is_known() -> None:
    def agent(task: MockTask) -> str:
        if task.parent_task_id is None:
            task.add_llm_cost("USD", Decimal("0.42"))
        return "Done."

    async with create_mock_sdk(agent) as sdk:
        following = await (await sdk.ask("Work.")).next("And then?")
        await following.result()
        assert await following.llm_cost() == TaskLLMCost(by_currency={})


async def test_no_except_of_the_function_holds_back_the_end_of_its_task() -> None:
    after = []

    def agent(task: MockTask) -> None:
        try:
            task.fail("BILLING_LIMIT_EXCEEDED")
        except Exception:  # noqa: BLE001 -- the clause that the test is about
            after.append("It went on.")

    with pytest.raises(TaskFailedError):
        await result_of(agent)
    assert after == []


async def test_the_connection_is_lost_for_good_even_while_a_function_runs() -> None:
    runs, ends = asyncio.Event(), asyncio.Event()

    async def agent(task: MockTask) -> None:
        async with asyncio.TaskGroup() as group:
            group.create_task(task.call_tool("count_all", {}))
            await runs.wait()
            task.disconnect()

    sdk = create_mock_sdk(agent)

    @sdk.tool(description="Count every product.", timeout=timedelta(minutes=1))
    async def count_all() -> int:
        runs.set()
        await ends.wait()
        return 8

    # A test never waits: neither for a new try, nor for an answer that nobody takes.
    async with asyncio.timeout(2):
        task = await sdk.ask("Can we ship?", task_id="order-1042")
        for call in (
            task.result,
            task.status,
            task.llm_cost,
            sdk.libraries.list,
            lambda: sdk.ask("Can we ship?", task_id="order-1042"),
        ):
            with pytest.raises(DualeAIConnectionError) as error:
                await call()
            assert error.value.retryable
        assert error.value.task_id == "order-1042"
        ends.set()
        await sdk.close()


@pytest.mark.parametrize("in_a_group", [False, True])
async def test_a_loss_after_some_text_ends_the_reading_even_inside_a_group_of_tasks(*, in_a_group: bool) -> None:
    read = asyncio.Event()

    async def agent(task: MockTask) -> None:
        task.write("Hel")
        await read.wait()
        if not in_a_group:
            task.disconnect()
        # The group puts what ends it in an error of its own.
        async with asyncio.TaskGroup():
            task.disconnect()

    async with (
        create_mock_sdk(agent) as sdk,
        aclosing((await sdk.ask("Greet.", streaming=True)).stream_text()) as texts,
    ):
        assert await anext(texts) == "Hel"
        read.set()
        with pytest.raises(DualeAIConnectionError):
            await anext(texts)


async def test_a_task_takes_as_long_as_its_function(monkeypatch: pytest.MonkeyPatch) -> None:
    loop, answers, hours = asyncio.get_running_loop(), asyncio.Event(), 0
    clock = loop.time
    monkeypatch.setattr(loop, "time", lambda: clock() + 3600 * hours)

    async def agent(_: MockTask) -> str:
        await answers.wait()
        return "Done."

    async with create_mock_sdk(agent) as sdk:
        reading = asyncio.create_task((await sdk.ask("Work.")).result())
        for hours in range(10):  # noqa: B007 -- the clock above reads it
            await asyncio.sleep(0.005)
        answers.set()
        assert await reading == "Done."


async def test_no_result_waits_for_a_stream_that_never_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()
    now = loop.time()
    # No time passes: whatever waits, even a little, has no end.
    monkeypatch.setattr(loop, "time", lambda: now)
    reading = asyncio.create_task(result_of(lambda _: "Done."))
    for _ in range(1_000):
        await asyncio.sleep(0)
    assert reading.done()
    assert reading.result() == "Done."


async def test_an_error_of_the_function_comes_out_as_it_is() -> None:
    fault = RangeError("The test is wrong")

    async def agent(task: MockTask) -> None:
        task.write("Hel")
        raise fault

    async with create_mock_sdk(agent) as sdk:
        task = await sdk.ask("Greet.", task_id="greeting-1", streaming=True)
        lines = []
        for read in (
            task.result,
            lambda: anext(task.stream_text()),
            task.status,
            task.llm_cost,
            lambda: task.stop("Late"),
            lambda: task.next("On."),
        ):
            with pytest.raises(RangeError) as error:
                while True:
                    await read()
            assert error.value is fault
            lines.append(len(error.traceback))
        # The last line is the one of the test, whoever reads.
        assert error.traceback[-1].name == "agent"
        # A second reading adds no line to the first.
        with pytest.raises(RangeError) as again:
            await task.next("On.")
        assert len(again.traceback) == lines[-1]

    # pytest ends a test with an error that is no `Exception`.
    with pytest.raises(pytest.fail.Exception, match="should not run"):
        await result_of(lambda _: pytest.fail("This should not run"))

    # The SDK meets this one by itself too, when Duale AI does not answer.
    async def slow(_: MockTask) -> None:
        raise TimeoutError("The test is slow")

    with pytest.raises(TimeoutError, match=r"^The test is slow$"):
        await result_of(slow)


class RangeError(Exception):
    """An error of the test."""


def test_an_error_of_the_function_is_told_once_when_tools_are_declared(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def agent(task: MockTask) -> None:
        assert await task.call_tool("lookup_stock", {"sku": "sku-1"}) == "9 left"

    async def work() -> None:
        async with create_mock_sdk(agent) as sdk:
            declare(sdk, lambda _: "8 left")
            with pytest.raises(AssertionError):
                await (await sdk.ask("Work.")).result()
            # The client goes on, such as with the next test that shares it.
            await asyncio.sleep(0.01)

    asyncio.run(work())
    # asyncio reports here an error that nobody read.
    gc.collect()
    assert caplog.records == []


async def test_the_function_cannot_say_what_duale_ai_never_says() -> None:
    wrong: list[tuple[Agent, type[Exception], str]] = [
        (lambda task: task.fail("NO_SUCH_CODE"), ValueError, 'Duale AI has no error code "NO_SUCH_CODE".'),
        (lambda task: task.stop("wallet_empty", ""), ValueError, '"reason" is refused: String should have at least 1'),
        (lambda task: task.stop("bored", "Enough"), ValueError, '"cause" is refused: Input should be'),  # ty: ignore[invalid-argument-type] -- the fault itself
        (lambda task: task.add_llm_cost("usd", Decimal(1)), ValueError, '"currency" is refused: String should match'),
        (lambda task: task.add_llm_cost("USD", Decimal(-1)), ValueError, '"amount" is refused: Input should be'),
        (lambda task: task.add_llm_cost("USD", Decimal("NaN")), ValueError, '"amount" is refused: Input should be'),
        (lambda task: task.add_llm_cost("USD", 0.42), TypeError, '"amount" takes a Decimal'),  # ty: ignore[invalid-argument-type] -- the fault itself
    ]
    for agent, kind, says in wrong:
        with pytest.raises(kind) as error:
            await result_of(agent)
        assert str(error.value).startswith(says)


# call_tool()


async def test_a_call_runs_the_declared_function_and_gives_what_the_model_would_read() -> None:
    calls = []

    async def agent(task: MockTask) -> str:
        answer = await task.call_tool("read_stock", {"sku": "sku-1", "since": date(2026, 12, 28)})
        return json.dumps(answer)

    async with create_mock_sdk(agent) as sdk:

        @sdk.tool(description="Units in stock.", timeout=timedelta(seconds=5))
        async def read_stock(sku: str, since: date, ctx: ToolContext) -> dict[str, object]:
            calls.append((sku, since, ctx.task_id, ctx.remaining_seconds() <= 5))
            return {"available": 8, "at": date(2026, 12, 29)}

        task = await sdk.ask("Look.", task_id="order-1042")
        assert json.loads(await task.result()) == {"available": 8, "at": "2026-12-29"}
    assert calls == [("sku-1", date(2026, 12, 28), "order-1042", True)]


async def test_a_call_that_fails_raises_the_text_that_the_model_would_read() -> None:
    def fail(sku: str) -> object:
        raise LookupError("Only 3 units are left") from ValueError("a password")

    calls: list[tuple[dict[str, object], str]] = [
        ({"sku": "sku-1"}, "LookupError: Only 3 units are left"),
        # Checked first: the function never sees it.
        ({"sku": 1}, 'RefusedInput: "sku": Input should be a valid string'),
    ]
    for inputs, says in calls:

        async def agent(task: MockTask, inputs: dict[str, object] = inputs) -> object:
            return await task.call_tool("lookup_stock", inputs)

        async with create_mock_sdk(agent) as sdk:
            declare(sdk, fail)
            with pytest.raises(RuntimeError) as error:
                await (await sdk.ask("Look.")).result()
        assert str(error.value) == says


def test_the_function_can_give_up_a_call(caplog: pytest.LogCaptureFixture) -> None:
    async def work() -> str:
        ends = asyncio.Event()

        async def agent(task: MockTask) -> str:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.01):
                    await task.call_tool("count_all", {})
            # The first answer comes now, and nobody waits for it.
            ends.set()
            return str(await task.call_tool("count_all", {}))

        async with create_mock_sdk(agent) as sdk:

            @sdk.tool(description="Count every product.", timeout=timedelta(minutes=1))
            async def count_all() -> str:
                await ends.wait()
                return "8 left"

            return await (await sdk.ask("Look.")).result()

    assert asyncio.run(work()) == "8 left"
    gc.collect()
    assert caplog.records == []


async def test_a_call_of_a_function_that_is_not_declared_says_how_to_declare_it() -> None:
    says = (
        'No function "lookup_stock" is declared on this mock: declare your functions in one function that receives '
        "the client."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(says)}$"):
        await result_of(lambda task: task.call_tool("lookup_stock", {"sku": "sku-1"}))

    async with create_mock_sdk(lambda task: task.call_tool("lookup_stocks", {})) as sdk:
        declare(sdk, lambda _: 8)
        with pytest.raises(ValueError, match=r'"lookup_stocks" .* Declared: lookup_stock\.$'):
            await (await sdk.ask("Look.")).result()


async def test_the_inputs_of_a_call_are_what_a_model_can_write() -> None:
    wrong: list[tuple[Agent, str]] = [
        (lambda task: task.call_tool("lookup_stock", "sku-1"), '"inputs" takes a dict with what the model sends'),  # ty: ignore[invalid-argument-type] -- the fault itself
        (lambda task: task.call_tool("lookup_stock", {"sku": object()}), '"inputs" has what JSON cannot hold'),
    ]
    for agent, says in wrong:
        async with create_mock_sdk(agent) as sdk:
            declare(sdk, lambda _: 8)
            with pytest.raises(TypeError, match=f"^{says}"):
                await (await sdk.ask("Look.")).result()


async def test_a_function_is_called_without_an_agent_for_whom_the_test_chooses() -> None:
    async with create_mock_sdk() as sdk:

        @sdk.tool(description="Say who asks.", timeout=timedelta(minutes=1))
        async def whose(order: int, ctx: ToolContext) -> str:
            return f"Order {order} of {ctx.started_by.id}"

        ana = TaskParticipant(id="user:ana")
        assert await sdk.call_tool("whose", {"order": 1042}, started_by=ana) == "Order 1042 of user:ana"
        assert await sdk.call_tool("whose", {"order": 1042}) == "Order 1042 of service_account:mock-account"
        with pytest.raises(TypeError, match=r"^This create_mock_sdk\(\) has no Agent: give it the function that does"):
            await sdk.ask("Work.")


async def test_a_function_is_called_for_the_task_that_the_test_chooses() -> None:
    visitors = {"order-1042": "Ana"}
    async with create_mock_sdk() as sdk:

        @sdk.tool(description="Say who asks.", timeout=timedelta(minutes=1))
        async def whose(ctx: ToolContext) -> str:
            return visitors.get(ctx.task_id, "nobody")

        assert await sdk.call_tool("whose", {}, task_id="order-1042") == "Ana"
        # Another Task.
        assert await sdk.call_tool("whose", {}) == "nobody"
        # As for `ask()`.
        with pytest.raises(
            ValueError, match=r'^call_tool\(\) takes a "task_id" of 10 to 128 letters, digits, "_" or "-"'
        ):
            await sdk.call_tool("whose", {}, task_id="order 1042")


async def test_two_calls_at_once_of_one_task_say_the_same_task_and_two_names() -> None:
    """A key made of the Task and of what is ordered then makes one change, and one made of the call makes two."""
    seen: list[ToolContext] = []

    async def agent(task: MockTask) -> str:
        await asyncio.gather(*(task.call_tool("place_order", {}) for _ in range(2)))
        return "Ordered."

    async with create_mock_sdk(agent) as sdk:

        @sdk.tool(description="Order a chair.", timeout=timedelta(minutes=1))
        async def place_order(ctx: ToolContext) -> None:
            seen.append(ctx)
            await until(lambda: len(seen) == 2)

        await (await sdk.ask("Order it.", task_id="visit-1042")).result()
    assert [one.task_id for one in seen] == ["visit-1042", "visit-1042"]
    assert len({one.tool_call_id for one in seen}) == 2


async def test_a_call_says_when_its_function_was_too_slow_and_when_it_wants_another_host() -> None:
    async with create_mock_sdk() as sdk:

        @sdk.tool(description="Never end.", timeout=timedelta(milliseconds=20))
        async def hangs() -> None:
            await asyncio.Event().wait()

        @sdk.tool(description="Lose the database.", timeout=timedelta(minutes=1))
        async def lost() -> None:
            raise TryAnotherHost("No connection left.")

        with pytest.raises(RuntimeError, match=r"^TimeoutError: The function gave no answer in time\.$"):
            await sdk.call_tool("hangs", {})
        with pytest.raises(TryAnotherHost, match=r"^No connection left\.$"):
            await sdk.call_tool("lost", {})


def test_the_functions_are_listed_as_the_model_reads_them() -> None:
    sdk = create_mock_sdk()
    declare(sdk, lambda _: 8)
    assert sdk.tools == (
        {
            "name": "lookup_stock",
            "description": "Return the units available for one product.",
            "parameters": {
                "type": "object",
                "properties": {"sku": {"title": "Sku", "type": "string"}},
                "required": ["sku"],
                "additionalProperties": False,
            },
        },
    )


async def test_a_host_that_only_serves_waits_until_its_client_closes_which_lets_a_function_finish() -> None:
    sdk, starts, ends = create_mock_sdk(), asyncio.Event(), asyncio.Event()

    async def lookup(_: str) -> int:
        starts.set()
        await ends.wait()
        return 8

    declare(sdk, lookup)
    served = asyncio.create_task(sdk.serve_tools())
    call = asyncio.create_task(sdk.call_tool("lookup_stock", {"sku": "sku-1"}))
    await starts.wait()
    assert not served.done()
    closes = asyncio.create_task(sdk.close())
    await served
    ends.set()
    assert await call == {"result": 8}
    await closes


# The rest of the SDK, in memory


async def test_one_task_id_is_one_task_even_when_the_request_changes() -> None:
    seen = []

    async def agent(task: MockTask) -> str:
        seen.append(task.objective)
        await asyncio.sleep(0)
        return f"Answer {len(seen)}"

    async with create_mock_sdk(agent) as sdk:
        both = await asyncio.gather(*(sdk.ask(word, task_id="order-1042") for word in ("First.", "Second.")))
        third = await sdk.ask("Third.", task_id="order-1042")
        assert {await task.result() for task in (*both, third, sdk.open_task("order-1042"))} == {"Answer 1"}
    assert seen == ["First."]


async def test_a_task_that_nobody_asked_for_waits_until_somebody_does() -> None:
    async with create_mock_sdk(lambda _: "Done.") as sdk:
        early = sdk.open_task("order-1042")
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await early.result()
        assert (await early.stop("Wrong list")).task_id == "order-1042"

        reading = asyncio.create_task(early.result())
        await asyncio.sleep(0)
        await sdk.ask("Work.", task_id="order-1042")
        assert await reading == "Done."

        waiting = asyncio.create_task(sdk.open_task("order-1043").result())
        await asyncio.sleep(0)
    with pytest.raises(DualeAIConnectionError, match="closed"):
        await waiting


async def test_a_task_that_continues_one_that_nobody_asked_for_fails() -> None:
    async with create_mock_sdk(lambda _: pytest.fail("The function ran")) as sdk:
        with pytest.raises(TaskFailedError) as error:
            await (await sdk.open_task("order-1042").next("And then?")).result()
    assert (error.value.code, error.value.retryable) == ("PARENT_TASK_UNAVAILABLE", True)


async def test_stop_ends_a_task_and_its_function_cannot_go_on() -> None:
    stops, ended, after = asyncio.Event(), asyncio.Event(), []

    async def agent(task: MockTask) -> str:
        await stops.wait()
        try:
            task.write("Too late")
            after.append("It went on.")
        finally:
            ended.set()
        return "Too late"

    async with create_mock_sdk(agent) as sdk:
        task = await sdk.ask("Work.", task_id="order-1042", streaming=True)
        assert (await task.stop("Wrong supplier list")).task_id == "order-1042"
        stops.set()
        with pytest.raises(TaskStoppedError) as error:
            await task.result()
        assert (error.value.cause, error.value.reason) == ("stop_request", "Wrong supplier list")
        await ended.wait()
        # The end that came first stays.
        await task.stop("Again")
        with pytest.raises(TaskStoppedError, match="Wrong supplier list"):
            await task.result()
    assert after == []


async def test_a_page_reads_a_task() -> None:
    async with create_mock_sdk(lambda _: "Hello!") as sdk:
        page = (await sdk.ask("Greet.")).to_sse()
        blocks = [block async for block in page.body]
    assert blocks[1:] == [b'data: "Hello!"\n\n', b'event: done\ndata: {"status": "completed"}\n\n']


async def test_libraries_and_their_documents_are_kept() -> None:
    async with create_mock_sdk(lambda _: "Done.") as sdk:
        libraries = sdk.libraries
        library = await libraries.create("contracts/2026")
        assert (library.path, library.updated_by) == ("contracts/2026", "service_account:mock-agent")
        assert await libraries.create("contracts/2026") == library
        assert await libraries.get(library.id) == library
        tagged = await libraries.update(library.id, tags={"year": 2026})
        assert (tagged.path, tagged.tags) == ("contracts/2026", {"year": 2026})
        other = await libraries.create("contracts/2025")
        # Duale AI gives the newest first.
        assert await libraries.list() == (other, tagged)

        # 100 documents at a time when the call does not say how many.
        names = [f"{index}.txt" for index in range(101)]
        receipts = await libraries.upload(library.id, [FileData(b"a", name, f"The file {name}") for name in names])
        documents = [await libraries.wait_for_document(library.id, one.document_id) for one in receipts]
        assert [(one.filename, one.description, one.status, one.size_bytes) for one in documents] == [
            (name, f"The file {name}", "ready", 1) for name in names
        ]
        first = await libraries.list_documents(library.id)
        second = await libraries.list_documents(library.id, limit=500, cursor=first.next_cursor)
        assert (len(first.documents), len(second.documents), second.next_cursor) == (100, 1, None)
        assert (await libraries.list_documents(library.id, limit=len(names))).next_cursor is None
        for limit in (0, 501):
            with pytest.raises(ValueError, match='"limit" is refused'):
                await libraries.list_documents(library.id, limit=limit)
        assert {one.document_id for one in (*first.documents, *second.documents)} == {
            one.document_id for one in receipts
        }

        document_id = receipts[0].document_id
        await libraries.delete_document(library.id, document_id)
        await libraries.delete_document(library.id, document_id)
        with pytest.raises(BusinessError) as error:
            await libraries.get_document(library.id, document_id)
        assert error.value.code == "NOT_FOUND"
        with pytest.raises(DualeAIAuthError, match="Only a person"):
            await libraries.delete(library.id)


async def test_a_wrong_file_starts_no_task(tmp_path: Path) -> None:
    class Unplugged(io.BytesIO):
        """Can be read once, to be measured, and no longer when it is sent."""

        was_read = False

        def read(self, size: int | None = -1) -> bytes:
            if self.was_read:
                raise OSError(errno.EIO, "gone")
            piece = super().read(size)
            self.was_read = piece != b""
            return piece

    agent = Mock(return_value="Done.")
    (tmp_path / "empty.txt").touch()
    async with create_mock_sdk(agent) as sdk:
        for file in (tmp_path / "empty.txt", FileData(Unplugged(b"Clause 1"), "unplugged.txt")):
            with pytest.raises(LibraryUploadError) as error:
                await sdk.ask("Read.", files=[file])
            assert error.value.filename in ("empty.txt", "unplugged.txt")
    agent.assert_not_called()


# Around it


def test_one_mock_serves_several_event_loops_one_after_the_other() -> None:
    async def agent(task: MockTask) -> str:
        return f"{await task.call_tool('lookup_stock', {'sku': 'sku-1'})} left"

    sdk = create_mock_sdk(agent)
    declare(sdk, lambda _: "8")

    async def work(task_id: str) -> str:
        return await (await sdk.ask("Look.", task_id=task_id)).result()

    assert [asyncio.run(work(task_id)) for task_id in ("order-1042", "order-1043", "order-1042")] == ["8 left"] * 3
    # Kept for a later call, such as the one of the next page of a web server.
    assert asyncio.run(sdk.open_task("order-1043").result()) == "8 left"


def test_a_function_that_waits_for_nothing_ends_before_ask_does() -> None:
    sdk = create_mock_sdk(lambda _: "Done.")
    asyncio.run(sdk.ask("Work.", task_id="order-1042"))
    assert asyncio.run(sdk.open_task("order-1042").result()) == "Done."


def test_a_function_that_the_end_of_the_event_loop_cancels_says_what_to_correct() -> None:
    ended = []

    async def agent(task: MockTask) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(task.task_id)

    sdk = create_mock_sdk(agent)
    asyncio.run(sdk.ask("Work.", task_id="order-1042"))
    assert ended == ["order-1042"]
    with pytest.raises(RuntimeError, match=r"call ask\(\) and result\(\) inside the same one\.$"):
        asyncio.run(sdk.open_task("order-1042").result())


async def test_a_task_is_read_while_another_thread_works_on_it() -> None:
    answers = asyncio.Event()

    async def agent(task: MockTask) -> str:
        await answers.wait()
        return "Done."

    async with create_mock_sdk(agent) as sdk:
        await sdk.ask("Work.", task_id="order-1042")
        reading = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(sdk.open_task("order-1042").result())))
        await asyncio.sleep(0.05)
        assert not reading.done()
        answers.set()
        async with asyncio.timeout(5):
            assert await reading == "Done."


async def test_it_needs_no_network_and_no_setting_and_leaves_nothing_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "socket", Mock(side_effect=AssertionError("It opened a connection")))
    # Any reading of these would be refused.
    monkeypatch.setenv("DUALEAI_TOKEN", "not a token")
    monkeypatch.setenv("DUALEAI_AGENT_ID", "not an ID")
    monkeypatch.setenv("DUALEAI_ENDPOINT", "not an address")
    sdk = create_mock_sdk(lambda task: task.call_tool("lookup_stock", {"sku": "sku-1"}))
    declare(sdk, lambda _: "8 left")
    task = await sdk.ask("Look.", files=[FileData(b"Clause 1", "2026.txt")])
    assert await task.result() == "8 left"

    endless = create_mock_sdk(lambda _: asyncio.Event().wait())
    await endless.ask("Work.")
    lost = create_mock_sdk(lambda task: task.disconnect())
    declare(lost, lambda _: 8)
    with pytest.raises(DualeAIConnectionError):
        await (await lost.ask("Look.")).result()
    for one in (sdk, endless, lost):
        await one.close()
    assert asyncio.all_tasks() == {asyncio.current_task()}
