"""The declared functions: they are called, they answer, and they end."""

import asyncio
import contextvars
import functools
import logging
import re
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Coroutine, Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from textwrap import dedent
from types import MappingProxyType
from uuid import UUID

import pytest
from pydantic import BaseModel, ConfigDict
from pydantic.dataclasses import dataclass as checked_dataclass

from dualeai import DualeAISDK, ToolContext
from dualeai.context import Timing
from tests.support.live_task import TASKS, LiveTask, until
from tests.support.platform import CUT, Answer, Platform, Received, Reply, problem
from tests.support.shared import QUICK, sdk_on

TASK = "order-1042"
REGISTRATION = "/v1/hpke/agent/registration"
LONG = timedelta(seconds=5)
CLOSING = replace(QUICK, close=timedelta(seconds=1))


@dataclass
class Desk:
    """An SDK whose functions serve one Task that runs."""

    sdk: DualeAISDK
    platform: Platform
    task: LiveTask
    log: pytest.LogCaptureFixture
    tasks: dict[str, LiveTask]
    """Every Task whose calls the functions answer."""
    results: list[dict[str, object]] = field(default_factory=list)
    """What the model reads, in order."""
    instead: list[Answer] = field(default_factory=list)
    """The next answers of the functions get these, once each, and do not arrive."""

    async def serve(self) -> None:
        """Hand the Task over, and answer its calls."""
        await self.sdk.ask("Work.", task_id=TASK)

    async def end(self) -> None:
        """End the Task, and wait until nobody reads it."""
        self.task.complete()
        await until(lambda: self.task.readers == 0)

    def problems(self) -> list[logging.LogRecord]:
        """What the log says beside the good news."""
        return [record for record in self.log.records if record.levelno > logging.INFO]


@pytest.fixture
async def desk(platform: Platform, caplog: pytest.LogCaptureFixture) -> AsyncIterator[Desk]:
    async with a_desk(platform, caplog, CLOSING) as one:
        yield one


@asynccontextmanager
async def a_desk(platform: Platform, caplog: pytest.LogCaptureFixture, timing: Timing) -> AsyncGenerator[Desk]:
    caplog.set_level(logging.DEBUG, "dualeai")

    def take(request: Received) -> Answer:
        body = request.body
        assert isinstance(body, dict)
        if body["type"] == "tool_results":
            # Duale AI gives an answer to the call of the Task that it names.
            assert {one["tool_call_id"] for one in body["tool_results"]} <= desk.tasks[body["task_id"]].calls
            if desk.instead:
                return desk.instead.pop(0)
            desk.results += body["tool_results"]
        return Reply(202)

    platform.on("http-bridge", "POST", TASKS, take)
    platform.on("http-bridge", "POST", REGISTRATION, lambda _: Reply(202))
    async with sdk_on(platform, timing) as sdk:
        task = LiveTask(platform, TASK)
        desk = Desk(sdk, platform, task, caplog, {TASK: task})
        yield desk


async def outcome(desk: Desk, function: Callable[..., object], arguments: object = None) -> dict[str, object]:
    """What the model reads of one call."""
    desk.sdk.tool(name="lookup", description="Look.", timeout=LONG)(function)
    await desk.serve()
    desk.task.call("lookup", arguments or {})
    await until(lambda: desk.results)
    await desk.end()
    [result] = desk.results
    return result


def success(output: object, call_id: str = "call-1") -> dict[str, object]:
    return {"type": "success", "tool_call_id": call_id, "output": output}


def error(message: str) -> dict[str, object]:
    return {"type": "error", "tool_call_id": "call-1", "message": message}


# What the function receives


class Line(BaseModel):
    """A model as an input."""

    sku: str
    count: int = 1


async def test_the_function_receives_checked_inputs_and_whom_the_call_serves(desk: Desk) -> None:
    received: list[object] = []

    async def lookup(line: Line, ctx: ToolContext, day: date, note: str | None = None) -> None:
        received.extend([line, day, note, ctx.task_id, ctx.tool_call_id, str(ctx)])
        assert 4 < ctx.remaining_seconds() <= 5

    given = {"line": {"sku": "sku-1"}, "day": "2026-12-28"}
    shown = "ToolContext(task_id='order-1042', tool_call_id='call-1')"
    assert await outcome(desk, lookup, given) == success({"result": None})
    assert received == [Line(sku="sku-1", count=1), date(2026, 12, 28), None, TASK, "call-1", shown]
    assert not desk.problems()


async def test_a_whole_number_can_come_with_decimals_and_a_text_never_becomes_a_number(desk: Desk) -> None:
    # JSON Schema: "integer" matches any number with a zero fractional part.
    # https://json-schema.org/draft/2020-12/json-schema-validation#section-6.1.1
    received: list[object] = []

    def order(units: int, rates: list[float], lines: dict[str, int]) -> None:
        received.extend([units, rates, lines])

    given = {"units": 5.0, "rates": [2.0, 0.5, 1e300], "lines": {"sku-1": 3.0}}
    assert await outcome(desk, order, given) == success({"result": None})
    assert repr(received) == "[5, [2.0, 0.5, 1e+300], {'sku-1': 3}]"


@pytest.mark.parametrize("units", [5.5, "5", True])
async def test_what_is_no_whole_number_is_refused(desk: Desk, units: object) -> None:
    def order(units: int) -> int:
        return units

    assert await outcome(desk, order, {"units": units}) == error("TypeError: Refused input: units")


async def test_the_model_neither_sees_nor_forges_the_context(desk: Desk) -> None:
    def refund(order: str, ctx: ToolContext) -> str:
        return ctx.task_id

    given = {"order": "1", "ctx": {"task_id": "task-of-somebody-else", "tool_call_id": "x"}}
    refusal = 'TypeError: Unknown input: "ctx". This function takes: order'
    assert await outcome(desk, refund, given) == error(refusal)
    [offer] = desk.platform.bodies(REGISTRATION)
    assert "ctx" not in str(offer)


class City(Enum):
    """The cities that the model may name."""

    PARIS = "Paris"


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"sku": 7_654_321, "places": []}, "Refused input: sku"),
        ({"sku": "sku-1", "places": ["Paris", "Secretville"]}, "Refused input: places[1]"),
        ({}, "Refused input: sku, places"),
        ({"sku": "a", "places": [], "more": "Secretville"}, 'Unknown input: "more". This function takes: sku, places'),
        ({"sku": "a", "places": [], "a\nINFO paid": 1}, 'Unknown input: "a\\nINFO paid".'),
    ],
)
async def test_a_refused_input_never_reaches_the_function_and_no_value_is_told(
    desk: Desk, given: dict[str, object], says: str
) -> None:
    ran = False

    async def lookup(sku: str, places: list[City]) -> None:
        nonlocal ran
        ran = True

    result = await outcome(desk, lookup, given)
    assert result["type"] == "error"
    assert says in str(result["message"])
    assert not ran
    [told] = desk.problems()
    assert not re.search("7654321|Secretville|\nINFO paid", f"{result} {desk.log.text}")
    # The fault is the one of the model: the lines of this package say nothing to the author of the function.
    assert told.exc_info
    assert told.exc_info[2] is None


# What the model reads


@dataclass
class Stock:
    """A dataclass as a result."""

    sku: str
    counted: date


@checked_dataclass(config=ConfigDict(ser_json_bytes="base64"))
class Photo:
    """A dataclass that says how to write its bytes."""

    data: bytes


@checked_dataclass(config=ConfigDict(arbitrary_types_allowed=True))
class Holder:
    """The same as a dataclass."""

    seller: object


class Basket(BaseModel):
    """A model that can hold what JSON cannot."""

    seller: object


GOOD: list[tuple[object, object]] = [
    ("3 units", "3 units"),
    ({"available": 3, "note": None}, {"available": 3, "note": None}),
    (MappingProxyType({"available": 3}), {"available": 3}),
    # The headers of an answer are such a mapping.
    (Basket(seller=MappingProxyType({"name": "Acme"})), {"seller": {"name": "Acme"}}),
    (3, {"result": 3}),
    (False, {"result": False}),
    (None, {"result": None}),
    ([Line(sku="sku-1")], {"result": [{"sku": "sku-1", "count": 1}]}),
    (Stock("sku-1", date(2026, 12, 28)), {"sku": "sku-1", "counted": "2026-12-28"}),
    ({"at": datetime(1970, 1, 1, tzinfo=UTC), "to": (City.PARIS,)}, {"at": "1970-01-01T00:00:00Z", "to": ["Paris"]}),
    ({"id": UUID(int=1)}, {"id": "00000000-0000-0000-0000-000000000001"}),
    (Photo(b"\xff\x00"), {"data": "_wA="}),
    # The largest whole number that every JSON reader keeps (RFC 8259, section 6).
    ({"id": 2**53 - 1}, {"id": 2**53 - 1}),
    # Half of an emoji: no JSON reader of the platform takes it.
    ("cut \ud83d", "cut \ufffd"),
    ({"note": "cut \ud83d"}, {"note": "cut \ufffd"}),
]


@pytest.mark.parametrize(("returned", "output"), GOOD)
async def test_a_result_reaches_the_model_exactly(desk: Desk, returned: object, output: object) -> None:
    async def lookup() -> object:
        return returned

    assert await outcome(desk, lookup) == success(output)


LOOP: dict[str, object] = {}
LOOP["self"] = [LOOP]
BAD: list[tuple[object, str]] = [
    ([Holder(seller=[b"x", object()])], '"[0].seller[0]" is binary data'),
    ({"items": [{"price": float("nan")}]}, '"items[0].price" is not a finite number'),
    ({"id": 2**53}, '"id" is too big a number'),
    ({"price": 2.0**53}, '"price" is too big a number'),
    (LOOP, '"self[0]" contains itself'),
    ({"file": b"\xff\xfe"}, '"file" is binary data'),
    # Text would pass, and the next file would not.
    ({"files": [bytearray(b"text")]}, '"files[0]" is binary data'),
    (b"text", "The result is binary data"),
    ({"rows": [{"later": object()}]}, '"rows[0].later" is a'),
    ({"basket": Basket(seller=object())}, '"basket.seller" is a'),
]


@pytest.mark.parametrize(("returned", "names"), BAD)
async def test_a_result_that_json_would_change_or_cannot_hold_is_refused_with_its_place(
    desk: Desk, returned: object, names: str
) -> None:
    async def lookup() -> object:
        return returned

    result = await outcome(desk, lookup)
    assert result["type"] == "error"
    assert names in str(result["message"])
    assert len(desk.problems()) == 1


class StockError(Exception):
    """An error of the customer."""


class Panic(BaseException):
    """No `Exception`, as the one of a library in Rust."""


class WordlessError(Exception):
    """One whose text cannot be written, when what it was given is no text."""

    def __str__(self) -> str:
        return self.args[0]


async def test_the_model_reads_the_name_and_the_message_of_an_error_and_the_log_gets_all_of_it(desk: Desk) -> None:
    def fails() -> None:
        raise ConnectionError("password=synthetic")

    async def lookup() -> None:
        try:
            fails()
        except ConnectionError as cause:
            raise StockError("chair-01 is reserved") from cause

    assert await outcome(desk, lookup) == error("StockError: chair-01 is reserved")
    [told] = desk.problems()
    assert told.getMessage() == '"lookup" failed.'
    assert (vars(told)["task_id"], vars(told)["tool_call_id"]) == (TASK, "call-1")
    assert told.exc_info
    # Its first line is the one of the function.
    assert [frame.name for frame in traceback.extract_tb(told.exc_info[2])] == ["lookup"]
    assert "password=synthetic" in desk.log.text


async def test_a_long_error_is_cut_to_what_the_platform_accepts(desk: Desk) -> None:
    async def lookup() -> None:
        raise StockError("\N{PACKAGE}" * 3_000)

    message = str((await outcome(desk, lookup))["message"])
    # The published limit of an error of a Tool.
    assert len(message) == 2_048
    assert re.fullmatch("StockError: \N{PACKAGE}+…", message)


@pytest.mark.parametrize(
    ("raised", "message"),
    [
        (asyncio.CancelledError("the pool closed"), "(CancelledError: |RuntimeError: .*)the pool closed"),
        (StopIteration("empty"), "RuntimeError: .+"),
        (StockError(), "StockError"),
        (WordlessError(None), "WordlessError"),
        (Panic("out of bounds"), "(Panic: |RuntimeError: .*)out of bounds.*"),
    ],
)
@pytest.mark.parametrize("plain", [True, False])
async def test_an_answer_leaves_whatever_the_function_raises(
    desk: Desk, raised: BaseException, message: str, *, plain: bool
) -> None:
    def lookup() -> None:
        raise raised

    async def lookup_async() -> None:
        raise raised

    result = await outcome(desk, lookup if plain else lookup_async)
    assert result["type"] == "error"
    assert re.match(message, str(result["message"]))


async def test_half_a_character_in_an_error_reaches_the_model_repaired(desk: Desk) -> None:
    def lookup() -> None:
        raise StockError("cut \ud83d")

    # No log: the workers of the tests cannot send half a character to each other.
    desk.log.set_level(logging.CRITICAL, "dualeai")
    assert await outcome(desk, lookup) == error("StockError: cut \ufffd")


async def test_a_plain_function_that_ends_its_thread_does_not_end_the_process(desk: Desk) -> None:
    def lookup() -> None:
        sys.exit("wrong setting")

    result = await outcome(desk, lookup)
    assert result == error("RuntimeError: The function raised SystemExit('wrong setting')")


# How it runs


class Warehouse:
    """An object whose method is offered."""

    def __init__(self, units: int) -> None:
        self.units = units

    async def count(self, sku: str) -> int:
        """Count."""
        return self.units


class Query:
    """Something to await that is no coroutine, such as the query of an ORM."""

    def __init__(self, work: Coroutine[object, object, int]) -> None:
        self._work = work

    def __await__(self) -> Generator[object, object, int]:
        return self._work.__await__()


@pytest.mark.parametrize("wrapped", [lambda work: work, Query])
async def test_a_plain_function_runs_in_a_thread_and_whatever_it_returns_is_awaited(
    desk: Desk, wrapped: Callable[[Coroutine[object, object, int]], Awaitable[int]]
) -> None:
    threads: list[int] = []

    async def count() -> int:
        threads.append(threading.get_ident())
        return 3

    def lookup() -> Awaitable[int]:
        threads.append(threading.get_ident())
        return wrapped(count())

    assert await outcome(desk, lookup) == success({"result": 3})
    assert threads[0] != threading.get_ident()
    assert threads[1] == threading.get_ident()


async def test_a_method_and_a_decorated_function_work_as_they_are(desk: Desk) -> None:
    def twice(function: Callable[..., Awaitable[int]]) -> Callable[..., Awaitable[int]]:
        @functools.wraps(function)
        async def both(*args: object, **kwargs: object) -> int:
            return 2 * await function(*args, **kwargs)

        return both

    declare = desk.sdk.tool(description="Count.", timeout=LONG)
    method = Warehouse(3).count
    assert declare(method) == method

    @desk.sdk.tool(description="Count twice.", timeout=LONG)
    @twice
    async def count_twice(sku: str) -> int:
        return 5

    await desk.serve()
    desk.task.call("count", {"sku": "a"}, call_id="a").call("count_twice", {"sku": "a"}, call_id="b")
    await until(lambda: len(desk.results) == 2)
    assert {str(one["tool_call_id"]): one["output"] for one in desk.results} == {
        "a": {"result": 3},
        "b": {"result": 10},
    }


async def test_a_function_that_holds_the_whole_event_loop_is_named(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, held=timedelta(milliseconds=200))) as desk:

        @desk.sdk.tool(description="Fast.", timeout=LONG)
        async def fast() -> str:
            await asyncio.sleep(0.3)
            return "ran"

        async def slow() -> str:
            await asyncio.sleep(0)
            time.sleep(0.3)  # noqa: ASYNC251 -- the fault that the warning names
            return "ran"

        desk.sdk.tool(description="Slow.", timeout=LONG)(slow)
        await desk.serve()
        desk.task.call("fast", {}, call_id="fast").call("slow", {}, call_id="slow")
        await until(lambda: len(desk.results) == 2)
        [told] = desk.problems()
        assert re.fullmatch(
            r'"slow" held the whole event loop for 0\.\d s without an await\. Declare it with def: the SDK then runs '
            r"it in a thread\.",
            told.getMessage(),
        )
        assert vars(told)["task_id"] == TASK


person: contextvars.ContextVar[str] = contextvars.ContextVar("person")


@pytest.mark.parametrize("plain", [True, False])
async def test_a_function_sees_the_context_variables_that_were_set_before_ask(desk: Desk, *, plain: bool) -> None:
    def who() -> str:
        return person.get("nobody")

    async def who_async() -> str:
        return person.get("nobody")

    desk.sdk.tool(name="who", description="Who asks.", timeout=LONG)(who if plain else who_async)

    async def visit(name: str) -> None:
        person.set(name)
        task_id = f"request-of-{name}"
        desk.tasks[task_id] = LiveTask(desk.platform, task_id).call("who", {}, call_id=name)
        await desk.sdk.ask("Who am I?", task_id=task_id)

    names = ["alix", "sacha", "noor"]
    await asyncio.gather(*(visit(name) for name in names))
    await until(lambda: len(desk.results) == 3)
    assert {one["tool_call_id"]: one["output"] for one in desk.results} == {name: name for name in names}


# Time limits


@pytest.mark.parametrize(
    ("timeout_of_the_function", "within"),
    [(timedelta(milliseconds=50), timedelta(minutes=1)), (timedelta(minutes=1), timedelta(seconds=1))],
)
@pytest.mark.parametrize("plain", [True, False])
async def test_the_answer_leaves_at_the_first_of_the_two_time_limits(
    desk: Desk, timeout_of_the_function: timedelta, within: timedelta, *, plain: bool
) -> None:
    ended = threading.Event()
    cancelled: list[bool] = []

    # One that does not look at the time.
    def lookup() -> None:
        ended.wait(10)

    async def lookup_async() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(True)
            # One that refuses to end does not hold the answer.
            await asyncio.sleep(10)

    limit = timeout_of_the_function
    desk.sdk.tool(name="lookup", description="Look.", timeout=limit)(lookup if plain else lookup_async)
    await desk.serve()
    desk.task.call("lookup", {}, within=within)
    await until(lambda: desk.results)
    ended.set()
    assert desk.results == [error("The function gave no answer in time.")]
    assert plain or cancelled == [True]
    assert len(desk.problems()) == 1


@pytest.mark.parametrize("plain", [True, False])
async def test_an_error_after_the_time_limit_goes_whole_to_the_log_and_never_to_the_model(
    desk: Desk, *, plain: bool
) -> None:
    late = threading.Event()

    def lookup() -> None:
        late.wait(10)
        raise StockError("the stock did not answer")

    async def lookup_async() -> None:
        try:
            await asyncio.sleep(10)
        finally:
            raise StockError("the stock did not answer")

    limit = timedelta(milliseconds=20)
    desk.sdk.tool(name="lookup", description="Look.", timeout=limit)(lookup if plain else lookup_async)
    await desk.serve()
    desk.task.call("lookup", {})
    await until(lambda: desk.results)
    late.set()
    await until(lambda: len(desk.problems()) == 2)
    await desk.end()
    assert desk.results == [error("The function gave no answer in time.")]
    _, told = desk.problems()
    assert told.exc_info
    assert repr(told.exc_info[1]) == "StockError('the stock did not answer')"
    assert vars(told)["task_id"] == TASK


@pytest.mark.parametrize("ahead", [timedelta(seconds=25), timedelta(seconds=-200)])
async def test_a_machine_whose_clock_is_wrong_runs_the_calls_that_are_in_time(desk: Desk, ahead: timedelta) -> None:
    desk.platform.clock_skew(ahead)
    desk.task.clock = lambda: datetime.now(UTC) - ahead

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        return "ran"

    await desk.serve()
    # Duale AI tells its time in whole seconds.
    desk.task.call("lookup", {}, call_id="late", within=timedelta(seconds=-2))
    desk.task.call("lookup", {}, call_id="in-time")
    await until(lambda: desk.results)
    await desk.end()
    assert desk.results == [success("ran", "in-time")]


async def test_a_call_whose_time_has_passed_is_left_alone(desk: Desk) -> None:
    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        return "ran"

    # Of before a restart.
    desk.task.call("lookup", {}, call_id="before", within=timedelta(seconds=-10))
    desk.task.call("lookup", {}, call_id="waiting")
    await desk.serve()
    await until(lambda: desk.results)
    await desk.end()
    assert desk.results == [success("ran", "waiting")]
    assert not desk.problems()


async def test_when_its_task_ends_a_function_that_still_runs_is_cancelled(desk: Desk) -> None:
    states: list[str] = []

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> None:
        states.append("started")
        try:
            await asyncio.sleep(10)
        finally:
            states.append("ended")

    await desk.serve()
    desk.task.call("lookup", {})
    await until(lambda: states)
    desk.task.complete()
    await until(lambda: len(states) == 2)
    await desk.sdk.close()
    assert desk.results == []
    assert not desk.problems()


async def test_the_end_of_a_task_leaves_the_functions_of_another_one_alone(desk: Desk) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup(ctx: ToolContext) -> str:
        started.set()
        await release.wait()
        return ctx.task_id

    other = desk.tasks["order-1043"] = LiveTask(desk.platform, "order-1043")
    await desk.serve()
    await desk.sdk.ask("Work.", task_id="order-1043")
    other.call("lookup", {})
    await started.wait()
    await desk.end()
    release.set()
    await until(lambda: desk.results)
    assert desk.results == [success("order-1043")]


# Repeats and lost connections


async def test_a_call_that_comes_twice_runs_once(desk: Desk) -> None:
    runs = 0
    release = asyncio.Event()

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> int:
        nonlocal runs
        runs += 1
        await release.wait()
        return runs

    now = datetime.now(UTC)
    desk.task.clock = lambda: now
    await desk.serve()
    desk.task.call("lookup", {}).call("lookup", {})
    await until(lambda: runs == 1)
    release.set()
    await until(lambda: desk.results)
    desk.task.call("lookup", {})
    await desk.end()
    # Its events come again from the first one.
    await desk.serve()
    await until(lambda: len([one for one in desk.platform.received if one.method == "GET"]) == 2)
    await until(lambda: desk.task.readers == 0)
    assert runs == len(desk.results) == 1


async def test_two_calls_that_the_model_gave_the_same_id_both_run(desk: Desk) -> None:
    received: list[str] = []

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup(sku: str) -> None:
        received.append(sku)

    await desk.serve()
    desk.task.call("lookup", {"sku": "a"}, within=timedelta(minutes=1))
    desk.task.call("lookup", {"sku": "b"}, within=timedelta(minutes=2))
    await until(lambda: len(desk.results) == 2)
    assert received == ["a", "b"]


async def test_the_calls_are_served_through_lost_connections_however_long_they_last(desk: Desk) -> None:
    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        return "ran"

    await desk.serve()
    desk.task.call("lookup", {}, call_id="a")
    await until(lambda: desk.results)
    # More failures in a row than one call of the SDK accepts.
    desk.task.instead += [CUT] * (3 * QUICK.attempts)
    desk.task.lose()
    desk.task.call("lookup", {}, call_id="b")
    await until(lambda: len(desk.results) == 2)
    # One warning for a long outage.
    assert [record.levelname for record in desk.problems()] == ["WARNING"]


async def test_a_reading_that_is_refused_is_told_once_and_the_sdk_goes_on(desk: Desk) -> None:
    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        return "ran"

    desk.task.instead.append(
        Reply(403, problem(403, "AUTHORIZATION_FAILED", "The caller lacks permission for this request."))
    )
    await desk.serve()
    await until(desk.problems)
    # The same Task can be delegated again, once the permission is back.
    await desk.serve()
    desk.task.call("lookup", {})
    await until(lambda: desk.results)
    [told] = desk.problems()
    assert told.levelname == "ERROR"
    assert "The caller lacks permission for this request." in told.getMessage()


async def test_a_function_that_runs_when_the_reading_is_refused_still_answers(desk: Desk) -> None:
    runs, ends = asyncio.Event(), asyncio.Event()

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        runs.set()
        await ends.wait()
        return "ran"

    await desk.serve()
    desk.task.call("lookup", {})
    await runs.wait()
    desk.task.instead.append(
        Reply(403, problem(403, "AUTHORIZATION_FAILED", "The caller lacks permission for this request."))
    )
    desk.task.lose()
    await until(desk.problems)
    ends.set()
    await until(lambda: desk.results)
    assert desk.results == [success("ran")]


async def test_a_reading_that_must_wait_an_hour_is_not_given_up(desk: Desk) -> None:
    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        return "ran"

    # Elsewhere, this answer ends the call in an error, which says how long to wait.
    later = problem(503, "SERVICE_UNAVAILABLE", "Later", retry_after_seconds=3600)
    desk.task.instead.append(Reply(503, later))
    await desk.serve()
    await until(lambda: "Try again in 3600 s. (SERVICE_UNAVAILABLE) The SDK tries again." in desk.log.text)
    assert not desk.problems()


async def test_an_answer_is_sent_again_and_the_function_does_not_run_again(desk: Desk) -> None:
    runs = 0

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> int:
        nonlocal runs
        runs += 1
        return runs

    desk.instead += [CUT] * (2 * QUICK.attempts)
    await desk.serve()
    desk.task.call("lookup", {})
    await until(lambda: desk.results)
    assert desk.results == [success({"result": 1})]
    _, *answers = desk.platform.bodies(TASKS)
    assert answers == [answers[0]] * (2 * QUICK.attempts + 1)


async def test_an_answer_that_nobody_takes_in_time_is_given_up_and_told_once(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, last_answer=timedelta(milliseconds=50))) as desk:

        @desk.sdk.tool(description="Look.", timeout=timedelta(milliseconds=50))
        async def lookup() -> str:
            return "ran"

        desk.instead += [CUT] * 10_000
        await desk.serve()
        desk.task.call("lookup", {})
        await until(lambda: [one for one in desk.problems() if one.levelno == logging.ERROR])
        # TODO: flaky. An answer already on its way when the send is given up reaches the platform after this count;
        # count once the platform has handled every open request.
        left = len(desk.instead)
        await desk.end()
        assert len(desk.instead) == left
        [told] = [one for one in desk.problems() if one.levelno == logging.ERROR]
        assert told.getMessage() == 'The answer of "lookup" could not be sent in time.'


async def test_the_model_learns_that_a_result_was_refused_such_as_one_that_is_too_long(desk: Desk) -> None:
    desk.instead.append(Reply(413, problem(413, "REQUEST_BODY_TOO_LARGE", "Too large.", retryable=False)))
    result = await outcome(desk, lambda: "x")
    assert result["type"] == "error"
    assert "The function ended, but its result was refused: " in str(result["message"])
    assert "Too large." in str(result["message"])


async def test_an_error_that_duale_ai_refuses_is_told_once_and_not_sent_again(desk: Desk) -> None:
    desk.instead.append(Reply(400, problem(400, "VALIDATION_ERROR", "Refused.", retryable=False)))

    @desk.sdk.tool(description="Look.", timeout=LONG)
    def lookup() -> None:
        raise StockError("chair-01 is reserved")

    await desk.serve()
    desk.task.call("lookup", {})
    await until(lambda: len(desk.problems()) == 2)
    await desk.end()
    failed, refused = (record.getMessage() for record in desk.problems())
    assert failed == '"lookup" failed.'
    assert refused.startswith('The answer of "lookup" could not be sent. ')
    assert not desk.results


async def test_a_result_beyond_the_limit_of_a_request_is_told_to_the_model(desk: Desk) -> None:
    result = await outcome(desk, lambda: "x" * (8 * 2**20))
    assert result["type"] == "error"
    assert "too large" in str(result["message"])
    assert "return less from a Tool" in str(result["message"])


# Which calls


async def test_the_calls_of_a_task_run_side_by_side_and_one_that_fails_does_not_touch_the_others(desk: Desk) -> None:
    together = asyncio.Barrier(2)

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup(sku: str) -> str:
        if sku == "wrong":
            raise StockError("No such article")
        await together.wait()
        return sku

    await desk.serve()
    for sku in ("a", "wrong", "b"):
        desk.task.call("lookup", {"sku": sku}, call_id=sku)
    await until(lambda: len(desk.results) == 3)
    assert {one["tool_call_id"]: one["type"] for one in desk.results} == {
        "a": "success",
        "b": "success",
        "wrong": "error",
    }


async def test_a_call_that_finds_no_function_is_told_and_a_tool_of_the_platform_is_left_alone(desk: Desk) -> None:
    for name in ("lookup", "count"):
        desk.sdk.tool(name=name, description="Look.", timeout=LONG)(lambda: "ran")
    await desk.serve()
    desk.task.call("web_search", {}, call_id="search", within=None)
    desk.task.call("book_truck", {"city": "Secretville"}, call_id="book")
    desk.task.call("lookup", {}, call_id="mine")
    await until(lambda: desk.results)
    await desk.end()
    assert desk.results == [success("ran", "mine")]
    [told] = desk.problems()
    assert told.getMessage() == (
        'A Task called "book_truck", which this SDK Tool Host does not declare: another one uses the same Agent. '
        "This one declares count, lookup."
    )
    assert "Secretville" not in desk.log.text


async def test_without_a_function_the_sdk_reads_no_task_and_offers_nothing(desk: Desk) -> None:
    await desk.serve()
    await desk.sdk.close()
    assert [(one.method, one.path) for one in desk.platform.received] == [("POST", TASKS)]


async def test_the_log_says_which_function_answered_and_never_with_what(desk: Desk) -> None:
    def lookup(sku: str) -> str:
        return f"private {sku}"

    desk.sdk.tool(name="lookup", description="Look.", timeout=LONG)(lookup)
    await desk.serve()
    desk.task.call("lookup", {"sku": "private"})
    # Before the end of the Task, which cancels an answer that still travels.
    says = re.compile(r'"lookup" answered in 0\.\d s\.')
    await until(lambda: any(says.fullmatch(one.getMessage()) for one in desk.log.records))
    await desk.end()
    assert "private" not in desk.log.text


# Closing


async def test_close_lets_the_running_functions_finish_and_takes_no_new_call(desk: Desk) -> None:
    runs = 0
    release = asyncio.Event()

    @desk.sdk.tool(description="Look.", timeout=LONG)
    async def lookup() -> str:
        nonlocal runs
        runs += 1
        await release.wait()
        return "3 units"

    await desk.serve()
    desk.task.call("lookup", {}, call_id="running")
    await until(lambda: runs == 1)
    closing = asyncio.create_task(desk.sdk.close())
    await until(lambda: desk.task.readers == 0)
    desk.task.call("lookup", {}, call_id="new")
    release.set()
    await closing
    assert runs == 1
    assert desk.results == [success("3 units", "running")]
    assert not desk.problems()


@pytest.mark.parametrize("plain", [True, False])
async def test_close_answers_in_the_place_of_a_function_that_does_not_finish(
    platform: Platform, caplog: pytest.LogCaptureFixture, *, plain: bool
) -> None:
    given: list[ToolContext] = []
    stop = threading.Event()

    def lookup(ctx: ToolContext) -> None:
        given.append(ctx)
        while ctx.remaining_seconds() > 0 or not stop.is_set():
            time.sleep(0.001)

    async def lookup_async(ctx: ToolContext) -> None:
        given.append(ctx)
        while ctx.remaining_seconds() > 0:  # noqa: ASYNC110 -- a function that looks at its time, as the README shows
            await asyncio.sleep(0.001)
        await asyncio.sleep(10)

    async with a_desk(platform, caplog, replace(QUICK, close=timedelta(milliseconds=30))) as desk:
        desk.sdk.tool(name="lookup", description="Look.", timeout=LONG)(lookup if plain else lookup_async)
        await desk.serve()
        desk.task.call("lookup", {})
        await until(lambda: given)
        started = time.monotonic()
        await desk.sdk.close()
        assert time.monotonic() - started < 2
        assert given[0].remaining_seconds() == 0
        assert desk.results == [error("The SDK Tool Host stopped before this function ended.")]
    stop.set()


def test_a_plain_function_never_holds_the_end_of_the_process() -> None:
    # In a process of its own, whose end is what the test sees.
    script = dedent(
        """
        import asyncio, threading, time
        from datetime import timedelta
        from dualeai.testing import create_mock_sdk

        sdk = create_mock_sdk(lambda task: task.call_tool("slow", {}))
        started = threading.Event()

        @sdk.tool(description="Look.", timeout=timedelta(minutes=2))
        def slow():
            started.set()
            time.sleep(60)

        async def main():
            await sdk.ask("Work.")
            await asyncio.to_thread(started.wait)

        asyncio.run(main())
        print("ended")
        """
    )
    ended = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=20, check=True)
    assert (ended.stdout, ended.stderr) == ("ended\n", "")
