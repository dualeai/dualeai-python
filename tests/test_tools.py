"""The declared functions: what they receive, what the model reads of them, and how they run."""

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
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Generator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from textwrap import dedent
from types import MappingProxyType
from typing import Annotated
from uuid import UUID

import pytest
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue
from pydantic.dataclasses import dataclass as checked_dataclass

from dualeai import TaskParticipant, ToolContext
from dualeai.models.bridge import ToolHostHello
from tests.support.desk import CLOSING, TASK, UNITS, Desk, a_desk, answered, declare
from tests.support.live_task import TASKS, until
from tests.support.platform import Platform

LONG = timedelta(seconds=5)


@pytest.fixture
async def desk(platform: Platform, caplog: pytest.LogCaptureFixture) -> AsyncIterator[Desk]:
    async with a_desk(platform, caplog) as one:
        yield one


async def outcome(
    desk: Desk, function: Callable[..., object], inputs: Mapping[str, JsonValue] | None = None
) -> dict[str, JsonValue]:
    """What the model reads of one call, once the log says how it ended."""
    desk.sdk.tool(name="lookup", description="Look.", timeout=LONG)(function)
    await desk.sdk.ask("Work.", task_id=TASK)
    run = await desk.offer(inputs, limit=LONG)
    result = await answered(run)
    await until(lambda: [line for line in desk.lines() if run.tool_call_id in line])
    return result


def success(output: object) -> dict[str, object]:
    return {"type": "success", "output": output}


def error(message: str) -> dict[str, object]:
    return {"type": "error", "message": message}


# What the function receives


class Line(BaseModel):
    """A model as an input."""

    sku: str
    count: int = 1


async def test_the_function_receives_checked_inputs_and_whom_the_call_serves(desk: Desk) -> None:
    received: list[object] = []

    async def lookup(line: Line, ctx: ToolContext, day: date, note: str | None = None) -> None:
        received.extend([line, day, note, ctx])
        assert 0 < ctx.remaining_seconds() <= 5

    desk.sdk.tool(description="Look.", timeout=LONG)(lookup)
    await desk.sdk.ask("Work.", task_id=TASK)
    run = await desk.tool_calls.offer(
        "lookup",
        {"line": {"sku": "sku-1"}, "day": "2026-12-28"},
        task_id=TASK,
        limit=LONG,
        started_by="user:alix",
        corrected_by=("user:noor", "service_account:web-shop"),
    )
    assert await answered(run) == success({"result": None})
    line, day, note, ctx = received
    assert (line, day, note) == (Line(sku="sku-1", count=1), date(2026, 12, 28), None)
    assert isinstance(ctx, ToolContext)
    assert (ctx.task_id, ctx.tool_call_id) == (TASK, run.tool_call_id)
    assert str(ctx) == f"ToolContext(task_id='{TASK}', tool_call_id='{run.tool_call_id}')"
    assert ctx.started_by == TaskParticipant(id="user:alix")
    assert ctx.corrected_by == (TaskParticipant(id="user:noor"), TaskParticipant(id="service_account:web-shop"))
    assert not desk.problems()


async def test_a_whole_number_can_come_with_decimals_and_a_text_never_becomes_a_number(desk: Desk) -> None:
    # JSON Schema: "integer" matches any number with a zero fractional part.
    # https://json-schema.org/draft/2020-12/json-schema-validation#section-6.1.1
    received: list[object] = []

    def order(units: int, rates: list[float], lines: dict[str, int]) -> None:
        received.extend([units, rates, lines])

    given: dict[str, JsonValue] = {"units": 5.0, "rates": [2.0, 0.5], "lines": {"sku-1": 3.0}}
    assert await outcome(desk, order, given) == success({"result": None})
    assert repr(received) == "[5, [2.0, 0.5], {'sku-1': 3}]"


@pytest.mark.parametrize("units", [5.5, "5", True])
async def test_what_is_no_whole_number_is_refused(desk: Desk, units: JsonValue) -> None:
    def order(units: int) -> int:
        return units

    assert await outcome(desk, order, {"units": units}) == error(
        'RefusedInput: "units": Input should be a valid integer'
    )


async def test_the_model_neither_sees_nor_forges_the_context(desk: Desk) -> None:
    def refund(order: str, ctx: ToolContext) -> str:
        return ctx.task_id

    given: dict[str, JsonValue] = {"order": "1", "ctx": {"task_id": "task-of-somebody-else", "tool_call_id": "x"}}
    refusal = 'RefusedInput: "ctx" is unknown. This function takes: order'
    assert await outcome(desk, refund, given) == error(refusal)
    [hello] = desk.tool_calls.said(ToolHostHello)
    assert "ctx" not in str(hello.registrations)


class City(Enum):
    """The cities that the model may name."""

    PARIS = "Paris"


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"sku": 7_654_321, "places": []}, '"sku": Input should be a valid string'),
        ({"sku": "sku-1", "places": ["Paris", "Secretville"]}, '"places[1]": Input should be '),
        ({}, '"sku": Field required; "places": Field required'),
        ({"sku": "a", "places": [], "more": "Secretville"}, '"more" is unknown. This function takes: sku, places'),
        ({"sku": "a", "places": [], "a\nINFO paid": 1}, '"a\\nINFO paid" is unknown.'),
    ],
)
async def test_a_refused_input_never_reaches_the_function_and_no_value_is_told(
    desk: Desk, given: dict[str, JsonValue], says: str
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
    # The fault is the one of the model: the developer has nothing to repair.
    assert (told.levelname, told.exc_info) == ("WARNING", None)
    assert told.getMessage().startswith('"lookup" did not run: wrong input ')
    assert not re.search("7654321|Secretville|\nINFO paid", f"{result} {desk.log.text}")


async def test_the_model_reads_every_fault_at_once_with_the_words_of_your_own_check_and_the_log_only_the_names(
    desk: Desk,
) -> None:
    def to_come(day: date) -> date:
        if day < date(2026, 12, 29):
            raise ValueError(f"{day} has passed. Take a day from today on, as 2026-12-30")
        return day

    def book(
        day: Annotated[date, AfterValidator(to_come)],
        pallets: Annotated[int, Field(le=33)],
        seats: dict[str, int] | int,
    ) -> None: ...

    given: dict[str, JsonValue] = {"day": "2020-01-02", "pallets": 34, "seats": {"alix@example.com": "two"}}
    assert await outcome(desk, book, given) == error(
        'RefusedInput: "day": 2020-01-02 has passed. Take a day from today on, as 2026-12-30; '
        '"pallets": Input should be less than or equal to 33; '
        # One fault for each type of the union, whose names the model never wrote.
        '"seats.alix@example.com": Input should be a valid integer; "seats": Input should be a valid integer'
    )
    [told] = desk.problems()
    assert told.getMessage().startswith('"lookup" did not run: wrong input "day", "pallets", "seats". ')
    assert not re.search("2020-01-02|alix@example.com", desk.log.text)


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
    line = told.getMessage()
    assert line.startswith('"lookup" failed after 0.')
    assert " s: StockError: chair-01 is reserved. (service_account:web-shop, Task order-1042, call " in line
    assert vars(told)["task_id"] == TASK
    assert f"call {vars(told)['tool_call_id']})" in line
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
        (asyncio.CancelledError("the pool closed"), "CancelledError: the pool closed"),
        (StopIteration("empty"), "RuntimeError: .+"),
        (GeneratorExit("closed"), "(GeneratorExit: |RuntimeError: .*)closed"),
        (StockError(), "StockError"),
        (WordlessError(None), "WordlessError"),
        (Panic("out of bounds"), "Panic: out of bounds"),
        (SystemExit("wrong setting"), "SystemExit: wrong setting"),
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
    declare(desk.sdk, lookup)
    await desk.sdk.ask("Work.", task_id=TASK)
    assert await answered(await desk.offer()) == error("StockError: cut \ufffd")


async def test_an_interrupt_in_the_thread_of_a_plain_function_does_not_end_the_process(desk: Desk) -> None:
    def lookup() -> None:
        raise KeyboardInterrupt

    assert await outcome(desk, lookup) == error("RuntimeError: The function raised KeyboardInterrupt()")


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

    await desk.sdk.ask("Work.", task_id=TASK)
    runs = [await desk.offer({"sku": "a"}, tool=name) for name in ("count", "count_twice")]
    assert [await answered(run) for run in runs] == [success({"result": 3}), success({"result": 10})]


async def test_a_function_that_holds_the_whole_event_loop_is_named(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, held=timedelta(milliseconds=200))) as desk:

        async def fast() -> str:
            await asyncio.sleep(0.3)
            return "3 units"

        async def slow() -> str:
            await asyncio.sleep(0)
            time.sleep(0.3)  # noqa: ASYNC251 -- the fault that the warning names
            return "3 units"

        declare(desk.sdk, fast, name="fast")
        declare(desk.sdk, slow, name="slow")
        await desk.sdk.ask("Work.", task_id=TASK)
        assert await answered(await desk.offer(tool="fast")) == UNITS
        assert await answered(await desk.offer(tool="slow")) == UNITS
        [told] = desk.problems()
        assert re.fullmatch(
            r'"slow" held the whole event loop for \d\.\d s without an await\. Declare it with def: the SDK then runs '
            r"it in a thread\.",
            told.getMessage(),
        )
        assert vars(told)["task_id"] == TASK


person: contextvars.ContextVar[str] = contextvars.ContextVar("person")


@pytest.mark.parametrize("plain", [True, False])
async def test_a_function_sees_the_context_variables_that_were_set_before_ask(desk: Desk, *, plain: bool) -> None:
    def who() -> str:
        name = person.get("nobody")
        # For its own call alone.
        person.set("somebody else")
        return name

    async def who_async() -> str:
        return who()

    declare(desk.sdk, who if plain else who_async, name="lookup")

    async def visit(name: str) -> None:
        person.set(name)
        await desk.sdk.ask("Who am I?", task_id=f"request-of-{name}")
        for _ in range(2):
            assert await answered(await desk.offer(task_id=f"request-of-{name}")) == success(name)

    await asyncio.gather(*(visit(name) for name in ("alix", "sacha", "noor")))


# The size of a result


def nested(levels: int) -> JsonValue:
    """Lists inside one another, inside the object that every result travels in."""
    value: JsonValue = []
    for _ in range(levels - 2):
        value = [value]
    return value


async def test_a_result_holds_198_objects_and_lists_inside_one_another_and_no_more(desk: Desk) -> None:
    # The published limit of a result.
    assert await outcome(desk, lambda: nested(198)) == success({"result": nested(198)})
    desk.sdk.tool(name="deeper", description="Look.", timeout=LONG)(lambda: nested(199))
    await desk.sdk.ask("Work.", task_id="order-1043")
    assert await answered(await desk.offer(tool="deeper", task_id="order-1043")) == error(
        "TypeError: The result holds more than 198 objects and lists inside one another: ask for a smaller part, or "
        "return it as text"
    )


@pytest.mark.parametrize(
    ("returned", "characters"),
    [
        ("x" * 1_048_577, "1,048,577"),
        # Of its JSON: `{"result": ["…"]}` around the text.
        (["x" * 1_048_561], "1,048,577"),
        # Duale AI counts a character outside ASCII as it writes it in JSON: `\\u00e9`.
        ({"a": "\u00e9" * 174_762}, "1,048,581"),
        # And this one, of one byte: `\\u007f`.
        ({"a": "\x7f" * 174_762}, "1,048,581"),
    ],
)
async def test_a_result_above_the_limit_of_characters_is_refused_and_told_to_the_model(
    desk: Desk, returned: object, characters: str
) -> None:
    says = (
        f'The function "lookup" ran, but its result has {characters} characters, and a Tool returns at most 1,048,576.'
    )
    assert await outcome(desk, lambda: returned) == error(says)
    [told] = desk.problems()
    assert says.removesuffix(".") in told.getMessage()


async def test_a_result_that_takes_more_bytes_than_a_message_holds_is_refused_too(desk: Desk) -> None:
    # JSON writes each of these in 6 bytes. Duale AI ends the connection of a message above 4 MiB.
    result = await outcome(desk, lambda: "\x01" * 1_000_000)
    assert result["type"] == "error"
    assert re.fullmatch(
        r'The function "lookup" ran, but its result takes 6,000,\d{3} bytes, and a Tool returns at most 4,194,304\.',
        str(result["message"]),
    )


async def test_a_result_at_the_limit_of_characters_reaches_the_model(desk: Desk) -> None:
    assert await outcome(desk, lambda: "x" * 1_048_576) == success("x" * 1_048_576)


# Which calls


async def test_the_calls_of_a_task_run_side_by_side_and_one_that_fails_does_not_touch_the_others(desk: Desk) -> None:
    together = asyncio.Barrier(2)

    async def lookup(sku: str) -> str:
        if sku == "wrong":
            raise StockError("No such article")
        await together.wait()
        return sku

    declare(desk.sdk, lookup)
    await desk.sdk.ask("Work.", task_id=TASK)
    runs = [await desk.offer({"sku": sku}) for sku in ("a", "wrong", "b")]
    results = [await answered(run) for run in runs]
    assert results == [success("a"), error("StockError: No such article"), success("b")]


async def test_without_a_function_the_sdk_reads_no_task_and_connects_no_host(desk: Desk) -> None:
    await desk.sdk.ask("Work.", task_id=TASK)
    await desk.sdk.close()
    assert [(one.method, one.path) for one in desk.platform.received] == [("POST", TASKS)]
    assert desk.tool_calls.opened == 0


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
