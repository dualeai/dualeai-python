"""Read by the type checker alone: nothing here runs. Each function is what a developer writes.

`assert_type` names the type that the editor must show. A comment that ignores an error stands on each line that the
checker must refuse: it reports one that has nothing to ignore.
"""

from asyncio import TaskGroup, timeout
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, TypedDict, TypeVar, assert_type

from pydantic import BaseModel, Field, JsonValue
from typing_extensions import TypeForm

from dualeai import (
    AgentResponse,
    DualeAISDK,
    FileData,
    FileInput,
    LibraryDocumentReceipt,
    PriorityClass,
    ResultWord,
    RoutingPolicy,
    TaskLLMCost,
    TaskOutcome,
    TaskPage,
    TaskParticipant,
    TaskStopAccepted,
    TaskStoppedError,
    ToolContext,
    create_sdk,
)
from dualeai.testing import create_mock_sdk

T = TypeVar("T")
SOON = timedelta(seconds=5)


class Decision(BaseModel):
    supplier: str


@dataclass
class Point:
    x: int


class Row(TypedDict):
    sku: str


# The type of a result comes from the option `result`


async def the_forms_of_a_result(sdk: DualeAISDK) -> None:
    assert_type(await (await sdk.ask("x")).result(), str)
    assert_type(await (await sdk.ask("x", result="markdown", streaming=True)).result(), str)
    assert_type(await (await sdk.ask("x", result=Decision)).result(), Decision)
    assert_type(await (await sdk.ask("x", result=Point)).result(), Point)
    assert_type(await (await sdk.ask("x", result=Row)).result(), Row)
    assert_type(await (await sdk.ask("x", result=list[Decision])).result(), list[Decision])
    assert_type(await (await sdk.ask("x", result=dict[str, date])).result(), dict[str, date])
    assert_type(await (await sdk.ask("x", result=Decision | None)).result(), Decision | None)
    assert_type(await (await sdk.ask("x", result=Decision | Row)).result(), Decision | Row)
    assert_type(await (await sdk.ask("x", result=Literal["yes", "no"])).result(), Literal["yes", "no"])
    assert_type(await (await sdk.ask("x", result=Annotated[int, Field(ge=0)])).result(), int)
    assert_type(await (await sdk.ask("x", result={"type": "object"})).result(), JsonValue)
    assert_type(await (await sdk.ask("x", result=Decision, streaming=False)).result(), Decision)
    assert_type(await (await sdk.ask("x", result={"type": "object"}, streaming=False)).result(), JsonValue)


async def a_task_that_is_opened_or_continued(sdk: DualeAISDK) -> None:
    assert_type(sdk.open_task("order-1042"), AgentResponse[str])
    assert_type(sdk.open_task("order-1042", result="html"), AgentResponse[str])
    decided = sdk.open_task("order-1042", result=Decision)
    assert_type(decided, AgentResponse[Decision])
    # Without the option, the form stays the same.
    assert_type(await decided.next("x"), AgentResponse[Decision])
    assert_type(await decided.next("x", result="text", streaming=True), AgentResponse[str])
    assert_type(await decided.next("x", result=list[int]), AgentResponse[list[int]])
    assert_type(await decided.next("x", result={"type": "object"}), AgentResponse[JsonValue])
    assert_type(await decided.next("x", result=list[int], streaming=False), AgentResponse[list[int]])
    assert_type(await decided.next("x", result={"type": "object"}, streaming=False), AgentResponse[JsonValue])


async def what_a_task_gives(sdk: DualeAISDK) -> None:
    task = sdk.open_task("order-1042")
    assert_type(task.task_id, str)
    assert_type(task.stream_text(), AsyncGenerator[str, None])
    assert_type(task.to_sse(), TaskPage)
    assert_type(await task.stop("The customer cancelled."), TaskStopAccepted)
    outcome = await task.status()
    assert_type(outcome, TaskOutcome | None)
    if outcome is not None and outcome.started_at is not None and outcome.ended_at is not None:
        assert_type(outcome.ended_at - outcome.started_at, timedelta)
    cost = await task.llm_cost()
    assert_type(cost, TaskLLMCost | None)
    if cost is not None:
        assert_type(cost.by_currency["USD"], Decimal)


# What a developer writes around it


async def wrapped(sdk: DualeAISDK, form: TypeForm[T], *, priority: PriorityClass) -> T:
    """Take any form of a result."""
    return await (await sdk.ask("x", result=form, priority=priority)).result()


async def every_option(sdk: DualeAISDK, word: ResultWord, given: FileInput) -> None:
    files: Sequence[FileInput] = [
        Path("a.pdf"),
        (Path("b.pdf"), "The order."),
        FileData(data=b"x", filename="c.txt"),
        given,
    ]
    await sdk.ask(
        "x",
        task_id="order-1042",
        deadline=datetime.now(UTC) + timedelta(minutes=10),
        priority="fast",
        routing=RoutingPolicy(target_accuracy=0.9),
        files=files,
        result=word,
    )
    assert_type(await sdk.libraries.upload("library-1042", files), tuple[LibraryDocumentReceipt, ...])


def a_client_of_an_installation_of_your_own() -> DualeAISDK:
    return create_sdk(endpoint="https://duale.example.com", trusted_roots_file=Path("roots.public.pem"))


def a_task_seen_by_a_function(task: AgentResponse[Decision]) -> AgentResponse[BaseModel]:
    """Give a Task whose result is more precise than what is asked for."""
    return task


async def tasks_side_by_side(sdk: DualeAISDK) -> None:
    async with sdk, timeout(60), TaskGroup() as group:
        waiting = group.create_task(sdk.ask("x", result=Decision))
    assert_type(waiting.result(), AgentResponse[Decision])


async def functions(sdk: DualeAISDK) -> None:
    @sdk.tool(description="Count the units.", timeout=SOON)
    async def units(sku: str, ctx: ToolContext) -> int:
        assert_type(ctx.remaining_seconds(), float)
        assert_type(ctx.started_by.id, str)
        assert_type(ctx.corrected_by, tuple[TaskParticipant, ...])
        return len(sku + ctx.task_id)

    @sdk.tool(name="hours", description="Say when the shop opens.", timeout=SOON)
    def opening_hours() -> str:
        return "8 to 18"

    # The function stays what it was.
    assert_type(opening_hours(), str)
    # A test calls it with a `ToolContext` of its own.
    ann = TaskParticipant(id="user:ann")
    await units("sku-1042", ToolContext(task_id="order-1042", tool_call_id="call-1", timeout=SOON, started_by=ann))
    assert_type(await sdk.serve_tools(), None)


async def functions_by_hand() -> None:
    sdk = create_mock_sdk()
    ann = TaskParticipant(id="user:ann")
    answer = await sdk.call_tool("units", {"sku": "sku-1042"}, task_id="order-1042", started_by=ann)
    assert_type(answer, str | dict[str, JsonValue])
    assert_type(sdk.tools, tuple[dict[str, JsonValue], ...])


def why_it_stopped(error: TaskStoppedError) -> str:
    return "Reload the wallet" if error.cause == "wallet_empty" else ""


# What the checker refuses


async def refused(sdk: DualeAISDK, schema: Mapping[str, object]) -> None:
    # A value in the place of its type.
    await sdk.ask("x", result=Decision(supplier="a"))  # type: ignore
    await sdk.ask("x", result=5)  # type: ignore
    # Only text is sent while it is written.
    await sdk.ask("x", result=Decision, streaming=True)  # type: ignore
    await sdk.ask("x", result=schema, streaming=True)  # type: ignore
    # No such word, a misspelled option, and the old habit of another package.
    await sdk.ask("x", result="md")  # type: ignore
    await sdk.ask("x", prioritty="fast")  # type: ignore
    await sdk.ask("x", schema=Decision)  # type: ignore
    # A deadline is a moment, not a length. A text never names a file.
    await sdk.ask("x", deadline=SOON)  # type: ignore
    await sdk.ask("x", files=["2025.pdf"])  # type: ignore
    # Nothing can be recorded yet.
    (await sdk.open_task("order-1042").status()).status.upper()  # type: ignore
    (await sdk.open_task("order-1042").llm_cost()).by_currency.items()  # type: ignore
    # Opening a Task sends nothing.
    sdk.open_task("order-1042", priority="fast")  # type: ignore
    # A function is declared with its options, and a client by the names of its own.
    sdk.tool(why_it_stopped)  # type: ignore
    sdk.tool(description="x", timeout=5)  # type: ignore
    create_sdk("dualeai_0")  # type: ignore
    create_sdk(agent="invoice-review")  # type: ignore
    # A real client calls no function by hand.
    await sdk.call_tool("units", {})  # type: ignore


def refused_of_what_was_read(outcome: TaskOutcome, cost: TaskLLMCost) -> None:
    # A refused Task has no start, and one that runs has no end.
    outcome.started_at.timestamp()  # type: ignore
    outcome.ended_at.timestamp()  # type: ignore
    # What was read does not change.
    outcome.status = "completed"  # type: ignore
    cost.by_currency["USD"] = Decimal(0)  # type: ignore
