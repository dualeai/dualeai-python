"""A process that hosts its functions: what it says to Duale AI, and what it does when something breaks."""

import asyncio
import contextvars
import ctypes
import errno
import gc
import io
import logging
import re
import signal
import socket
import sys
import threading
import time
import traceback
from collections.abc import AsyncIterator, Callable, Generator
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

import aiohttp
import pytest
from hpke_http.keys import generate_root_key_pair  # noqa: TID251 -- the roots of another installation
from pydantic import Field, JsonValue

from dualeai import (
    BusinessError,
    ConfigurationError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAISDK,
    ToolContext,
    TryAnotherHost,
)
from dualeai.context import TIMING, Timing
from dualeai.models.bridge import (
    ToolHostHeartbeat,
    ToolHostHello,
    ToolHostOffer,
    ToolHostRegister,
    ToolHostSlots,
    ToolHostUnregister,
    ToolRunEndReason,
)
from tests.support.desk import (
    CLOSING,
    LONG,
    TASK,
    UNITS,
    Desk,
    Held,
    a_desk,
    a_log_that_raises,
    a_record_that_raises,
    answered,
    declare,
    release,
)
from tests.support.live_task import TASKS, LiveTask, settled, until
from tests.support.platform import (
    BRIDGE,
    CUT,
    EXCHANGE,
    HOSTS,
    WRONG_DATE,
    OuterAnswer,
    OuterReply,
    OuterRequest,
    OuterSocket,
    Platform,
    Reply,
    problem,
)
from tests.support.roots import ROOT, fingerprint_of, roots_file
from tests.support.shared import QUICK_HOST, sdk_on
from tests.support.tool_calls import Run

OTHER_TASK = "order-1043"
_SOON = timedelta(milliseconds=100)


@pytest.fixture
async def desk(platform: Platform, caplog: pytest.LogCaptureFixture) -> AsyncIterator[Desk]:
    async with a_desk(platform, caplog) as one:
        yield one


def hosting(**waits: timedelta) -> Timing:
    """The waits of the tests, with other ones for the host."""
    return replace(CLOSING, host=replace(QUICK_HOST, **waits))


def units() -> str:
    return "3 units"


async def serve(
    desk: Desk, function: Callable[..., object] = units, sdk: DualeAISDK | None = None
) -> asyncio.Task[None]:
    """Declare one function and serve it to every Task of its Agent, once both sides know it."""
    sdk, before = sdk or desk.sdk, serving(desk)
    declare(sdk, function)
    served = asyncio.create_task(sdk.serve_tools())
    await until(lambda: served.done() or serving(desk) > before)
    return served


def threads() -> set[threading.Thread]:
    """Those that the SDK starts: each is a daemon. The ones of Python's own pools are not: the platform has some."""
    return {one for one in threading.enumerate() if one.daemon}


def declare_long(sdk: DualeAISDK, number: int) -> None:
    """Declare a function whose description weighs what a real one can."""
    declare(sdk, units, name=f"lookup_{number}", description="x" * 1_000)


def serving(desk: Desk) -> int:
    """How many times an SDK heard that Duale AI knows what it serves."""
    return sum(line.startswith("Serving ") for line in desk.lines())


async def two_calls(desk: Desk) -> tuple[Held, Held, asyncio.Task[None]]:
    """Serve one function that two calls run, each until the test ends it: `short`, then `long`."""
    short, long = Held(), Held()

    async def lookup(which: str, ctx: ToolContext) -> str:
        return await (short if which == "short" else long).run(ctx)

    return short, long, await serve(desk, lookup)


def allowed(desk: Desk) -> int | None:
    """The offers that the host takes on its newest connection, as it last said there."""
    here = desk.tool_calls.opened
    said = [one.offers_allowed for link, one in desk.tool_calls.log if link == here and isinstance(one, ToolHostSlots)]
    return said[-1] if said else None


def beats(desk: Desk) -> list[ToolHostHeartbeat]:
    """Every heartbeat so far."""
    return desk.tool_calls.said(ToolHostHeartbeat)


def names(desk: Desk) -> list[list[tuple[int, str | None]]]:
    """The registrations that each `hello` named: their number and their Task."""
    return [
        [(one.registration, one.task_id) for one in hello.registrations]
        for hello in desk.tool_calls.said(ToolHostHello)
    ]


def whose(run: Run) -> str:
    """The end of each line about a call."""
    return f"(service_account:web-shop, Task {TASK}, call {run.tool_call_id})"


# One connection for everything


async def test_each_message_of_a_host_has_the_form_of_the_contract(desk: Desk) -> None:
    # Written by hand from the published schema: what reads it here is made of the same models as the SDK.
    ends = asyncio.Event()

    async def count_units(sku: str) -> int:
        await ends.wait()
        return 3

    desk.sdk.tool(description="Count the units of a product.", timeout=timedelta(seconds=90))(count_units)
    served = asyncio.create_task(desk.sdk.serve_tools())
    run = await desk.offer({"sku": "chair-01"}, tool="count_units")
    other = desk.another()
    declare(other, units)
    await other.ask("Work.", task_id=OTHER_TASK)
    await until(lambda: beats(desk) and beats(desk)[-1].runs)
    ends.set()
    await answered(run)
    await other.close()
    await desk.sdk.close()
    await served

    written = desk.tool_calls.written
    hello, slots, *_ = written
    process_id = str(hello.pop("process_id"))
    assert (str(UUID(process_id)), UUID(process_id).version) == (process_id, 4)
    count = {
        "name": "count_units",
        "description": "Count the units of a product.",
        "parameters": {
            "type": "object",
            "properties": {"sku": {"title": "Sku", "type": "string"}},
            "required": ["sku"],
            "additionalProperties": False,
        },
    }
    look = {
        "name": "lookup",
        "description": "Look.",
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }
    assert hello == {
        "type": "hello",
        "machine_name": socket.gethostname(),
        "number": 1,
        "registrations": [
            {"registration": 1, "agent_id": "stock-desk", "tools": [{"tool": count, "timeout_seconds": 90}]}
        ],
        "runs": [],
    }
    assert slots == {"type": "slots", "offers_allowed": 100, "stopping": False}
    named = {"tool_call_id": run.tool_call_id, "run": 1}
    beat = next(one for one in written if one["type"] == "heartbeat" and one["runs"])
    assert beat == {"type": "heartbeat", "number": beat["number"], "runs": [named]}
    # The others come at any moment.
    task = {
        "registration": 2,
        "agent_id": "stock-desk",
        "task_id": OTHER_TASK,
        "tools": [{"tool": look, "timeout_seconds": 60}],
    }
    others = [one for one in written[1:] if one["type"] not in ("slots", "heartbeat")]
    assert sorted(others[:2], key=lambda one: str(one["type"])) == [
        {"type": "confirm", **named},
        {"type": "register", "registrations": [task]},
    ]
    assert others[2:] == [
        {"type": "result", **named, "result": {"type": "success", "output": {"result": 3}}},
        {"type": "unregister", "registration": 2},
        {"type": "unregister", "registration": 1},
    ]


async def test_a_name_of_the_machine_that_is_too_long_is_cut(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "x" * 300)
    await serve(desk)
    # What the published schema takes.
    assert [one.machine_name for one in desk.tool_calls.said(ToolHostHello)] == ["x" * 255]


async def test_one_connection_carries_every_task_and_every_agent_and_all_of_them_come_back_after_a_cut(
    desk: Desk,
) -> None:
    declare(desk.sdk, units)
    await asyncio.gather(desk.sdk.ask("Work.", task_id=TASK), desk.sdk.ask("Work.", task_id=OTHER_TASK))
    await serve(desk, lambda: "5 invoices", desk.another(agent_id="invoice-desk"))
    assert desk.tool_calls.opened == 1

    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 2 and desk.tool_calls.registered == 3)
    first, second = desk.tool_calls.said(ToolHostHello)
    assert second.process_id == first.process_id
    # Duale AI named each set of functions: nobody sends them twice.
    assert [(one.tools, one.tools_id is None) for one in second.registrations] == [(None, False)] * 3
    # The same functions have one name for the Tasks of an Agent, and another one for another Agent.
    one_task, other_task, other_agent = [one.tools_id for one in second.registrations]
    assert one_task == other_task != other_agent
    runs = [await desk.offer(), await desk.offer(task_id=OTHER_TASK), await desk.offer(agent_id="invoice-desk")]
    assert [await answered(run) for run in runs] == [UNITS, UNITS, {"type": "success", "output": "5 invoices"}]
    # The number of a hello or of a heartbeat never goes back, whatever the connection.
    numbers = [one.number for _, one in desk.tool_calls.log if isinstance(one, ToolHostHello | ToolHostHeartbeat)]
    assert numbers == sorted(set(numbers))
    # For whoever looks for the cause.
    await until(lambda: "The connection to Duale AI was cut: WebSocket code 1006." in desk.lines(logging.DEBUG))


async def test_a_host_that_leaves_waits_until_duale_ai_answers_its_goodbye(desk: Desk) -> None:
    served = await serve(desk)
    desk.tool_calls.goodbye_takes = timedelta(milliseconds=200)
    await desk.sdk.close()
    await served
    await until(lambda: desk.tool_calls.goodbyes)
    # A connection that ends sooner can lose the last words on their way.
    assert desk.tool_calls.goodbyes == [True]
    assert desk.tool_calls.kinds[-2:] == ["unregister", "ended"]
    assert not any(" was cut: " in line for line in desk.lines(logging.DEBUG))


@pytest.mark.parametrize("last", ["a Task that ended", "a request that Duale AI refused"])
async def test_close_waits_for_the_goodbye_that_the_end_of_the_last_task_began(desk: Desk, last: str) -> None:
    declare(desk.sdk, units)
    desk.tool_calls.goodbye_takes = timedelta(milliseconds=200)
    if last == "a Task that ended":
        await desk.sdk.ask("Work.", task_id=TASK)
        await desk.end()
    else:
        refusal = Reply(402, problem(402, "BILLING_LIMIT_EXCEEDED", "Reload the wallet."))
        desk.platform.on("http-bridge", "POST", TASKS, lambda _: refusal)
        assert isinstance(await settled(desk.sdk.ask("Work.")), BusinessError)
    await until(lambda: not desk.tool_calls.links)
    await desk.sdk.close()
    assert desk.tool_calls.goodbyes == [True]


async def test_a_goodbye_without_an_answer_holds_neither_the_next_functions_nor_the_end_of_the_sdk(desk: Desk) -> None:
    declare(desk.sdk, units)
    await desk.sdk.ask("Work.", task_id=TASK)
    desk.tool_calls.goodbye_takes = LONG
    await desk.end()
    # Nothing is left to host: it says goodbye.
    await until(lambda: not desk.tool_calls.links)
    await desk.sdk.ask("Work.", task_id=OTHER_TASK)
    assert await answered(await desk.offer(task_id=OTHER_TASK)) == UNITS
    async with asyncio.timeout(10):
        await desk.sdk.close()


async def test_a_task_that_is_asked_for_twice_at_once_has_one_registration_which_ends_with_the_task(desk: Desk) -> None:
    declare(desk.sdk, units)
    await asyncio.gather(*(desk.sdk.ask("Work.", task_id=TASK) for _ in range(2)))
    assert names(desk) == [[(1, TASK)]]
    assert desk.tool_calls.said(ToolHostRegister) == []
    await desk.end()
    # Nothing is left to host. Duale AI said so: nobody here has to read the Task, nor to take the functions back.
    await until(lambda: not desk.tool_calls.links)
    assert {one.method for one in desk.platform.received} == {"POST"}
    assert desk.tool_calls.said(ToolHostUnregister) == []


async def test_a_function_that_is_added_is_offered_to_the_next_task(desk: Desk) -> None:
    declare(desk.sdk, units)
    await desk.sdk.ask("Work.", task_id=TASK)
    declare(desk.sdk, lambda: "4 trucks", name="book_truck")
    await desk.sdk.ask("Work.", task_id=OTHER_TASK)
    run = await desk.offer(tool="book_truck", task_id=OTHER_TASK)
    assert await answered(run) == {"type": "success", "output": "4 trucks"}
    [registered] = desk.tool_calls.said(ToolHostRegister)
    assert [tool.tool.name for tool in registered.registrations[0].tools or []] == ["book_truck", "lookup"]


async def test_a_task_that_duale_ai_refuses_keeps_no_function_and_the_same_request_can_be_sent_at_once(
    desk: Desk,
) -> None:
    answers = [Reply(402, problem(402, "BILLING_LIMIT_EXCEEDED", "Reload the wallet.")), Reply(202)]
    desk.platform.on("http-bridge", "POST", TASKS, lambda _: answers.pop(0))
    desk.tasks[TASK] = LiveTask(desk.platform, TASK)
    declare(desk.sdk, units)
    assert isinstance(await settled(desk.sdk.ask("Work.", task_id=TASK)), BusinessError)
    await desk.sdk.ask("Work.", task_id=TASK)
    await until(lambda: desk.tool_calls.said(ToolHostUnregister))
    assert await answered(await desk.offer()) == UNITS
    await desk.end()
    await until(lambda: not desk.tool_calls.links)
    # Duale AI ended the second one itself.
    assert [one.registration for one in desk.tool_calls.said(ToolHostUnregister)] == [1]


async def test_a_request_that_fails_takes_no_function_from_its_task_that_runs(desk: Desk) -> None:
    declare(desk.sdk, units)
    await desk.sdk.ask("Work.", task_id=TASK)
    refusal = Reply(402, problem(402, "BILLING_LIMIT_EXCEEDED", "Reload the wallet."))
    desk.platform.on("http-bridge", "POST", TASKS, lambda _: refusal)
    assert isinstance(await settled(desk.sdk.ask("Work.", task_id=TASK)), BusinessError)
    assert await answered(await desk.offer()) == UNITS


async def test_a_task_that_is_asked_for_again_while_its_functions_end_gives_its_result(desk: Desk) -> None:
    declare(desk.sdk, units)
    await desk.sdk.ask("Work.", task_id=TASK)
    [link] = desk.tool_calls.links
    earlier = dict(link.registrations)
    # The host still waits for this receipt.
    desk.tool_calls.lost["receipt"] = 1
    run = await desk.offer()
    await answered(run)
    await desk.end()
    link.registrations = earlier
    assert await answered(await desk.offer()) == release(may_have_acted=False)
    assert await (await desk.sdk.ask("Work.", task_id=TASK)).result() == "done"
    run.say("receipt", refused_because=None)
    await until(lambda: not desk.tool_calls.links)


async def test_a_task_that_had_ended_before_it_is_asked_for_again_gives_its_result_and_keeps_no_function(
    desk: Desk,
) -> None:
    desk.tasks[TASK] = LiveTask(desk.platform, TASK).complete("Hello.")
    declare(desk.sdk, units)
    assert await (await desk.sdk.ask("Work.", task_id=TASK)).result() == "Hello."
    await until(lambda: not desk.tool_calls.links)
    assert not desk.problems()


async def test_the_end_of_a_task_that_got_lost_comes_with_the_next_connection(desk: Desk) -> None:
    declare(desk.sdk, units)
    for task_id in (TASK, OTHER_TASK):
        await desk.sdk.ask("Work.", task_id=task_id)
    desk.tool_calls.lost["closed"] = 1
    await desk.end(TASK)
    for times in (2, 3):
        desk.tool_calls.cut()
        await until(lambda count=times: len(names(desk)) == count)
        # This answer comes after all that Duale AI said on this connection.
        assert await answered(await desk.offer(task_id=OTHER_TASK)) == UNITS
    assert names(desk)[1:] == [[(1, TASK), (2, OTHER_TASK)], [(2, OTHER_TASK)]]


async def test_ask_beside_serve_tools_adds_no_registration(desk: Desk) -> None:
    await serve(desk)
    await desk.sdk.ask("Work.", task_id=TASK)
    assert desk.tool_calls.registered == 1
    assert await answered(await desk.offer()) == UNITS


async def test_an_sdk_that_closes_ends_its_own_functions_alone_and_the_last_one_ends_the_host(desk: Desk) -> None:
    before = threads()
    served, other = await serve(desk), desk.another(agent_id="invoice-desk")
    still = await serve(desk, sdk=other)
    await desk.sdk.close()
    await served
    await until(lambda: desk.tool_calls.registered == 1)
    assert await answered(await desk.offer(agent_id="invoice-desk")) == UNITS

    await other.close()
    await still
    # A server can have one SDK for each of its own customers, who come and go.
    await until(lambda: threads() <= before)
    assert (desk.tool_calls.opened, desk.tool_calls.links) == (1, [])

    await serve(desk, sdk=desk.another(agent_id="contract-desk"))
    assert await answered(await desk.offer(agent_id="contract-desk")) == UNITS
    first, second = desk.tool_calls.said(ToolHostHello)
    assert second.process_id != first.process_id


async def test_an_offer_that_crosses_the_end_of_its_functions_goes_back_as_never_started(desk: Desk) -> None:
    served = await serve(desk)
    await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
    # So does one for a function that this host does not have.
    assert await answered(await desk.offer(tool="refund")) == release(may_have_acted=False)
    [link] = desk.tool_calls.links
    earlier = dict(link.registrations)
    await desk.sdk.close()
    await served
    # It left before Duale AI heard of the end.
    await until(lambda: len(link.registrations) == 1)
    link.registrations = earlier
    assert await answered(await desk.offer()) == release(may_have_acted=False)
    # Both came: Duale AI counts them, and the 100 slots are free.
    await until(lambda: allowed(desk) == 102)


async def test_an_sdk_that_nobody_closed_nor_holds_leaves_nothing_once_another_one_comes(desk: Desk) -> None:
    async def visit(customer: str) -> None:
        token = desk.platform.token_of(customer)
        sdk = sdk_on(desk.platform, CLOSING, token=token, agent_id="stock-desk")
        declare(sdk, units)
        await sdk.ask("Work.", task_id=f"order-{customer}")
        await desk.end(f"order-{customer}")

    await visit("bakery")
    of_one = len(threads())
    for customer in ("florist", "garage"):
        await visit(customer)
    gc.collect()
    await serve(desk)
    await until(lambda: len(threads()) <= of_one)
    assert await answered(await desk.offer()) == UNITS


async def test_the_connection_of_an_sdk_that_nobody_holds_leaves_with_its_last_task(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(linger=LONG)) as desk:

        async def handler() -> None:
            sdk = sdk_on(platform, desk.timing, token=platform.token_of("bakery"), agent_id="stock-desk")
            declare(sdk, units)
            await sdk.ask("Work.", task_id=TASK)

        await handler()
        gc.collect()
        # Its Task still runs when the functions of another token come.
        await serve(desk)
        assert len(desk.tool_calls.links) == 2
        await desk.end()
        await until(lambda: len(desk.tool_calls.links) == 1)


async def test_a_function_goes_on_when_nobody_holds_the_sdk_nor_the_answer(desk: Desk) -> None:
    held = Held()

    async def handler() -> None:
        sdk = sdk_on(desk.platform, CLOSING, agent_id="stock-desk")
        declare(sdk, held.run)
        await sdk.ask("Work.", task_id=TASK)

    await handler()
    gc.collect()
    run = await desk.offer()
    await until(lambda: held.starts == 1)
    gc.collect()
    # Python would end it in the next turns of the event loop.
    await asyncio.sleep(0.1)
    held.ends.set()
    assert await answered(run) == UNITS
    await desk.end()

    def nothing_is_open() -> bool:
        gc.collect()
        return desk.platform.connections() == 0

    await until(nothing_is_open)


async def test_a_task_that_ends_keeps_the_host_for_the_next_one(desk: Desk) -> None:
    declare(desk.sdk, units)
    for task_id in (TASK, OTHER_TASK):
        await desk.sdk.ask("Work.", task_id=task_id)
        assert await answered(await desk.offer(task_id=task_id)) == UNITS
        await desk.end(task_id)
        await until(lambda: not desk.tool_calls.links)
    first, second = desk.tool_calls.said(ToolHostHello)
    assert second.process_id == first.process_id
    # A registration that ended has a number that nothing else gets.
    assert names(desk) == [[(1, TASK)], [(2, OTHER_TASK)]]


async def test_the_next_task_uses_the_connection_of_the_one_that_ended_and_close_ends_it(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(linger=LONG)) as desk:
        declare(desk.sdk, units)
        for task_id in (TASK, OTHER_TASK):
            await desk.sdk.ask("Work.", task_id=task_id)
            assert await answered(await desk.offer(task_id=task_id)) == UNITS
            await desk.end(task_id)
        # The two offers that came, and no other one: no call can start here.
        await until(lambda: allowed(desk) == 2)
        assert (desk.tool_calls.opened, desk.tool_calls.goodbyes) == (1, [])
        desk.tool_calls.goodbye_takes = timedelta(milliseconds=200)
        await desk.sdk.close()
        assert desk.tool_calls.goodbyes == [True]


async def test_what_the_request_needs_comes_while_duale_ai_takes_the_functions(desk: Desk) -> None:
    def keys() -> int:
        return desk.platform.outer_count("GET", BRIDGE)

    desk.tool_calls.is_silent = True
    declare(desk.sdk, units)
    asking = asyncio.create_task(desk.sdk.ask("Work.", task_id=TASK))
    # One for the connection of the host, and one for the request.
    await until(lambda: keys() == 2 and desk.tool_calls.said(ToolHostHello))
    assert desk.platform.received == []
    desk.tool_calls.is_silent = False
    desk.tool_calls.cut()
    await asking
    assert keys() == 2


@pytest.mark.parametrize("state", ["opens a connection", "waits before the next try"])
async def test_close_ends_a_host_that_is_not_connected(
    platform: Platform, caplog: pytest.LogCaptureFixture, state: str
) -> None:
    opens = asyncio.Event()

    async def way(one: OuterRequest) -> OuterReply | None:
        if state == "waits before the next try":
            return OuterReply(503) if one.path == BRIDGE else None
        if one.is_websocket:
            opens.set()
            await asyncio.Event().wait()
        return None

    timing = replace(CLOSING, host=replace(QUICK_HOST, tries=(LONG,)))
    async with a_desk(platform, caplog, timing) as desk:
        before = threads()
        platform.intercept(way)
        declare(desk.sdk, units)
        served = asyncio.create_task(desk.sdk.serve_tools())
        # It says that it tries again just before it waits.
        await until(lambda: opens.is_set() or desk.lines())
        await desk.sdk.close()
        await served
        # A server can have one SDK for each of its own customers, who come and go.
        await until(lambda: threads() <= before)


async def test_sdks_that_come_while_others_leave_all_have_a_host(platform: Platform, desk: Desk) -> None:
    visitors, turns = 8, 5

    def visit() -> None:
        async def ask() -> None:
            async with sdk_on(platform, CLOSING, agent_id="stock-desk") as sdk:
                declare(sdk, units)
                await sdk.ask("Work.")

        for _ in range(turns):
            asyncio.run(ask())

    before = threads()
    for _ in range(visitors):
        threading.Thread(target=visit, daemon=True).start()
    await until(lambda: threads() <= before)
    assert len(desk.tasks) == visitors * turns


async def test_close_lets_a_call_end_and_gives_a_longer_one_back_before_it_is_cancelled(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, close=timedelta(milliseconds=300))) as desk:
        short, long, served = await two_calls(desk)
        ended, given = await desk.offer({"which": "short"}), await desk.offer({"which": "long"})
        await until(lambda: short.starts + long.starts == 2)
        assert long.contexts[0].remaining_seconds() > 1
        closing = asyncio.create_task(desk.sdk.close())
        # The function reads what it has left.
        await until(lambda: long.contexts[0].remaining_seconds() < 1)
        short.ends.set()
        await asyncio.gather(closing, served)
        assert ended.results == [UNITS]
        # Cancelled first, its error would have been the answer that the model reads.
        assert (given.results, long.cancelled) == ([release(may_have_acted=True)], 1)
        [told] = desk.problems()
        assert told.levelname == "WARNING"
        assert told.getMessage() == f'"lookup" released the call: this host stops. {whose(given)}'


async def test_the_lines_of_a_call_are_the_ones_of_the_visitor_who_asked(desk: Desk) -> None:
    visitor: contextvars.ContextVar[str] = contextvars.ContextVar("visitor", default="nobody")
    seen: list[tuple[str, str]] = []

    class Diary(logging.Handler):
        """A log that says whose request each line serves, as the one of a web server does."""

        def emit(self, record: logging.LogRecord) -> None:
            seen.append((record.getMessage().partition(" ")[0], visitor.get()))

    async def lookup() -> str:
        return visitor.get()

    diary = Diary(logging.INFO)
    logging.getLogger("dualeai").addHandler(diary)
    try:
        declare(desk.sdk, lookup)
        visitor.set("alix")
        await desk.sdk.ask("Work.", task_id=TASK)
        assert await answered(await desk.offer()) == {"type": "success", "output": "alix"}
        await until(lambda: ('"lookup"', "alix") in seen)
        # The connection serves every visitor.
        refusing(desk.platform, OuterReply(503))
        desk.tool_calls.cut()
        await until(lambda: ("Duale", "nobody") in seen)
    finally:
        logging.getLogger("dualeai").removeHandler(diary)


# Before the Task


@pytest.mark.parametrize("is_beside_serve_tools", [True, False])
async def test_a_task_is_handed_over_only_once_duale_ai_has_its_functions(
    platform: Platform, caplog: pytest.LogCaptureFixture, *, is_beside_serve_tools: bool
) -> None:
    # A cut never makes `ask()` wait as long as a host without a call.
    timing = replace(CLOSING, host=replace(QUICK_HOST, back_idle=(LONG, LONG)))
    async with a_desk(platform, caplog, timing) as desk:
        if is_beside_serve_tools:
            desk.tool_calls.lost["registered"] = 1
            served = asyncio.create_task(serve(desk))
            await until(lambda: desk.tool_calls.registered)
        else:
            # The host works by then: the cut is no failure to reach Duale AI.
            declare(desk.sdk, units)
            await desk.sdk.ask("Work.", task_id=OTHER_TASK)
            desk.tool_calls.lost["registered"] = 1
        asked, before = asyncio.create_task(desk.sdk.ask("Work.", task_id=TASK)), len(beats(desk))
        # A request takes far less.
        await until(lambda: len(beats(desk)) > before + 1)
        assert TASK not in desk.tasks
        desk.tool_calls.cut()
        await asked
        assert TASK in desk.tasks
        if is_beside_serve_tools:
            await served


async def test_a_function_that_duale_ai_refuses_is_named_in_the_error_and_no_task_starts(desk: Desk) -> None:
    field, message = "registrations[0].tools[1].tool.parameters.properties.sku", "Input should be an object"
    errors = [{"message": message, "details": f"`{field}` is not valid: {message}", "field": field}]
    refusal = problem(422, "VALIDATION_ERROR", "The registration of the Tools is not valid.", errors=errors)
    desk.tool_calls.refusals["stock-desk"] = refusal
    declare(desk.sdk, units)
    declare(desk.sdk, units, name="refund")
    results = [await settled(one) for one in [desk.sdk.ask("One."), desk.sdk.ask("Two.")]]
    for error in results:
        assert isinstance(error, BusinessError)
        assert error.code == "VALIDATION_ERROR"
        says = (
            'The registration of the Tools is not valid. "refund" parameters.properties.sku: Input should be an object.'
        )
        assert says in str(error)
    assert results[0] is not results[1]
    assert desk.platform.received == []
    # The Agent of another SDK, on the same token, is not touched.
    await serve(desk, sdk=desk.another(agent_id="invoice-desk"))


async def test_a_refused_function_is_named_wherever_its_registration_stands_in_the_message(desk: Desk) -> None:
    says, message = (
        "A Tool's input schema is larger than the input schema limit.",
        "The schema is larger than 16384 bytes.",
    )
    errors = [{"message": message, "details": "d", "field": "registrations[1].tools[0].tool.parameters"}]
    desk.tool_calls.refusals["invoice-desk"] = problem(422, "TOOL_SCHEMA_TOO_LARGE", says, errors=errors)
    other = desk.another(agent_id="invoice-desk")
    declare(desk.sdk, units)
    declare(other, units, name="refund")
    _, refused = (asyncio.create_task(settled(one.serve_tools())) for one in (desk.sdk, other))
    assert f'{says} "refund" parameters: {message}' in str(await refused)
    assert [len(one) for one in names(desk)] == [2]


async def test_an_agent_whose_tools_the_token_may_not_host_is_named_before_and_after_duale_ai_took_them(
    desk: Desk,
) -> None:
    await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
    served, trace_id = await serve(desk), "0af7651916cd43dd8448eb211c80319c"
    desk.tool_calls.deny("stock-desk", problem(403, "AUTHORIZATION_FAILED", "No right.", trace_id=trace_id))
    errors = [await settled(served), await settled(desk.sdk.ask("Work."))]
    says = (
        f"The token that ends in {desk.platform.token[-4:]} may not host Tools for Agent stock-desk: it needs "
        "agent:register_tools. Check the Agent: DUALEAI_AGENT_ID or create_sdk(agent_id=…) names it, by the ID on its "
        "page in the Platform. Without this setting, the SDK uses the ID of the token's service account."
    )
    for error in errors:
        assert isinstance(error, DualeAIAuthError)
        assert (str(error), error.code) == (says, "AUTHORIZATION_FAILED")
    [told] = desk.problems()
    assert (told.levelname, told.getMessage(), vars(told)["trace_id"]) == ("ERROR", says, trace_id)
    # The other Agent is served as before.
    assert await answered(await desk.offer(agent_id="invoice-desk")) == UNITS
    # Duale AI ended both registrations: nothing is left to take back.
    assert desk.tool_calls.said(ToolHostUnregister) == []


@pytest.mark.parametrize("keeps", ["nothing", "another Agent"])
async def test_a_right_that_is_lost_lets_the_running_functions_end_and_nothing_of_them_counts(
    platform: Platform, caplog: pytest.LogCaptureFixture, keeps: str
) -> None:
    async with a_desk(platform, caplog, hosting(stop=timedelta(milliseconds=300))) as desk:
        short, long, served = await two_calls(desk)
        if keeps == "another Agent":
            await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
        runs = [await desk.offer({"which": which}) for which in ("short", "long")]
        await until(lambda: short.starts + long.starts == 2)
        desk.tool_calls.deny("stock-desk", problem(403, "AUTHORIZATION_FAILED", "No right."))
        await until(desk.problems)
        # The function reads what it has left.
        await until(lambda: long.contexts[0].remaining_seconds() < 1)
        if keeps == "another Agent":
            # Its connection stays, and can still say that another host has them.
            for run in runs:
                run.say("stop", reason="moved")
            # It heard them: this came after.
            assert await answered(await desk.offer(agent_id="invoice-desk")) == UNITS
        short.ends.set()
        assert isinstance(await settled(served), DualeAIAuthError)
        await until(lambda: long.cancelled == 1 and len(desk.problems()) == 3)
        lines = desk.lines(logging.WARNING)
        for run in runs:
            end = f" s, for nothing: this host may no longer serve it. {whose(run)}"
            assert any(line.endswith(end) for line in lines)
            assert run.results == []


async def test_a_right_that_is_lost_refuses_the_next_task_while_the_functions_end(desk: Desk) -> None:
    one = Held()
    served = await serve(desk, one.run)
    await desk.offer()
    await until(lambda: one.starts == 1)
    desk.tool_calls.deny("stock-desk", problem(403, "AUTHORIZATION_FAILED", "No right."))
    await until(desk.problems)
    error = await settled(desk.sdk.ask("Work.", task_id=OTHER_TASK))
    assert not served.done()
    one.ends.set()
    lost = await settled(served)
    assert isinstance(error, DualeAIAuthError)
    assert (str(error), error.task_id) == (str(lost), OTHER_TASK)
    # Nobody would answer its calls.
    assert desk.tasks == {}


async def test_a_call_that_waits_for_a_slot_never_starts_once_the_right_is_lost(desk: Desk) -> None:
    sdk, one = desk.another(max_concurrent_tools=1), Held()
    declare(sdk, one.run)
    await sdk.ask("Work.", task_id=TASK)
    # The host goes on for this one.
    await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
    # Two wait: the end of the first one starts no other one.
    *_, last = [await desk.offer() for _ in range(3)]
    await until(lambda: last.is_confirmed and one.starts == 1)
    desk.tool_calls.deny("stock-desk", problem(403, "AUTHORIZATION_FAILED", "No right."))
    await until(desk.problems)
    # The slot is free again.
    one.ends.set()
    await sdk.close()
    assert await answered(await desk.offer(agent_id="invoice-desk")) == UNITS
    assert one.starts == 1
    # The four offers that came, and every slot of the SDK that stays.
    await until(lambda: allowed(desk) == 104)


async def test_a_value_after_moved_leaves_no_more_once_the_right_is_lost(desk: Desk) -> None:
    one = Held()
    one.ignores_the_cancellation = True
    served = await serve(desk, one.run)
    await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    run.say("stop", reason="moved")
    await until(lambda: one.cancelled == 1)
    desk.tool_calls.deny("stock-desk", problem(403, "AUTHORIZATION_FAILED", "No right."))
    await until(desk.problems)
    one.ends.set()
    assert isinstance(await settled(served), DualeAIAuthError)
    # What left before it would have come first.
    assert await answered(await desk.offer(agent_id="invoice-desk")) == UNITS
    assert run.results == []


async def test_functions_that_are_too_large_for_one_message_are_refused_with_their_size(desk: Desk) -> None:

    def look(product: Annotated[str, Field(description="x" * 70_000)]) -> str:
        return product

    for number in range(64):
        declare(desk.sdk, look, name=f"look_{number}")
    error = await settled(desk.sdk.ask("Work."))
    assert isinstance(error, ConfigurationError)
    assert re.fullmatch(
        r"These functions take 4,[\d,]+ bytes, and Duale AI takes at most 4,194,304: shorten their descriptions and "
        r"their inputs, or declare fewer functions\.",
        str(error),
    )
    assert desk.platform.received == []


async def test_only_duale_ai_says_that_there_are_too_many_functions(desk: Desk) -> None:
    desk.tool_calls.refusals["stock-desk"] = problem(422, "TOO_MANY_TOOLS", "Too many Tools.")
    for number in range(300):
        declare(desk.sdk, units, name=f"look_{number}")
    error = await settled(desk.sdk.ask("Work."))
    assert isinstance(error, BusinessError)
    assert error.code == "TOO_MANY_TOOLS"


async def test_the_first_message_of_a_connection_stays_small_whatever_is_declared(desk: Desk) -> None:
    served, tries = [], 0

    def away(_: OuterRequest) -> OuterAnswer:
        nonlocal tries
        tries += 1
        return OuterReply(503)

    desk.platform.intercept(away)
    for agent_id in ("stock-desk", "invoice-desk", "contract-desk"):
        sdk = desk.another(agent_id=agent_id)
        # Those of two Agents are more than one piece.
        for number in range(40):
            declare_long(sdk, number)
        served.append(asyncio.create_task(sdk.serve_tools()))
    await until(lambda: tries > 3)
    desk.platform.intercept(lambda _: None)
    await until(lambda: desk.tool_calls.registered == 3)
    assert [len(one) for one in names(desk)] == [1]
    assert [len(one.registrations) for one in desk.tool_calls.said(ToolHostRegister)] == [1, 1]
    assert "part" not in desk.tool_calls.kinds
    # Once Duale AI knows them, their names are enough.
    await until(lambda: serving(desk) == 3)
    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 2 and desk.tool_calls.registered == 3)
    assert [len(one) for one in names(desk)] == [1, 3]
    await asyncio.gather(*(one.close() for one in desk.others), *served)


async def test_the_first_message_after_a_cut_names_what_duale_ai_accepted_whatever_waits_beside_it(desk: Desk) -> None:
    # Duale AI has not accepted the first functions yet, and they are more than one piece.
    desk.tool_calls.lost["registered"] = 1
    large = desk.another(agent_id="invoice-desk")
    for number in range(70):
        declare_long(large, number)
    waits = asyncio.create_task(serve(desk, sdk=large))
    await until(lambda: desk.tool_calls.registered)
    await serve(desk)
    desk.tool_calls.cut()
    await until(lambda: len(names(desk)) == 2)
    # The contract: functions that this message does not name are over.
    assert names(desk)[1] == [(2, None)]
    await waits


async def test_duale_ai_asks_for_the_functions_again_when_it_no_longer_knows_them(desk: Desk) -> None:
    await serve(desk)
    desk.tool_calls.forgets_tools = True
    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 2 and desk.tool_calls.registered == 1)
    assert desk.tool_calls.said(ToolHostHello)[1].registrations[0].tools is None
    [again] = desk.tool_calls.said(ToolHostRegister)
    assert len(again.registrations[0].tools or []) == 1
    assert await answered(await desk.offer()) == UNITS


async def test_a_name_that_duale_ai_no_longer_knows_is_still_the_one_that_the_next_connection_says(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # With the functions themselves, `hello` holds them once for each Task, and becomes too large.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        for number in range(70):
            declare_long(desk.sdk, number)
        await serve(desk, lambda: "x" * 500_000)
        # Two on the first connection, three on the second: the result waits on both.
        desk.tool_calls.lost["heartbeat"] = 5
        run = await desk.offer()
        await until(lambda: len(beats(desk)) == 2)
        desk.tool_calls.forgets_tools = True
        desk.tool_calls.cut()
        # Duale AI asks for the functions, which wait behind the result.
        await until(lambda: len(beats(desk)) == 4)
        desk.tool_calls.links[0].say({"type": "heartbeat_request"})
        await until(lambda: len(beats(desk)) == 5)
        desk.tool_calls.forgets_tools = False
        desk.tool_calls.cut()
        assert (await answered(run))["type"] == "success"
        assert [one.registrations[0].tools for one in desk.tool_calls.said(ToolHostHello)[1:]] == [None, None]


async def test_the_functions_of_many_tasks_at_once_travel_whole_a_few_times_and_let_the_heartbeats_pass(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        await serve(desk, units, desk.another())
        for number in range(30):
            declare_long(desk.sdk, number)
        await asyncio.gather(*(desk.sdk.ask("Work.", task_id=f"order-{number}") for number in range(2_000, 2_060)))
        whole = [one for one in desk.tool_calls.said(ToolHostRegister) if one.registrations[0].tools is not None]
        # The first one, then those that make four pieces together, after which the others wait for an answer.
        assert len(whole) < 10
        assert beats(desk)


async def test_a_task_with_new_functions_does_not_wait_for_a_large_result(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        await serve(desk, lambda: "x" * 500_000)
        desk.tool_calls.lost["heartbeat"] = 2
        run = await desk.offer()
        await until(lambda: beats(desk))
        other = desk.another()
        declare(other, units, name="count")
        await other.ask("Work.", task_id=OTHER_TASK)
        assert run.results == []


# Slots


async def test_a_host_says_how_many_offers_it_takes_and_gives_back_the_one_that_crosses_its_last_slot(
    desk: Desk,
) -> None:
    # The contract: the offers that came on the connection, plus the calls that this host can start now.
    one = Held()
    await serve(desk, one.run, desk.another(max_concurrent_tools=2))
    await until(lambda: allowed(desk) == 2)
    first, second = await desk.offer(), await desk.offer()
    await until(lambda: one.starts == 2)
    assert allowed(desk) == 2
    third = await desk.offer()
    assert await answered(third) == release(may_have_acted=False)
    await until(lambda: allowed(desk) == 3)
    one.ends.set()
    assert [await answered(first), await answered(second)] == [UNITS] * 2
    await until(lambda: allowed(desk) == 5)
    assert one.starts == 2


async def test_each_connection_hears_of_the_slots_and_counts_its_own_offers(desk: Desk) -> None:
    await serve(desk)
    desk.tool_calls.cut()
    # The same number again: Duale AI offers nothing on a connection that did not say it.
    await until(lambda: desk.tool_calls.opened == 2 and allowed(desk) == 100)
    assert await answered(await desk.offer()) == UNITS
    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 3 and allowed(desk))
    assert allowed(desk) == 100


async def test_a_task_that_ask_hands_over_gives_this_host_all_its_calls_and_those_above_the_slots_wait_here(
    desk: Desk,
) -> None:
    sdk, one = desk.another(max_concurrent_tools=1), Held()
    declare(sdk, one.run)
    await sdk.ask("Work.", task_id=TASK)
    first, second = await desk.offer(), await desk.offer()
    await until(lambda: first.is_confirmed and second.is_confirmed)
    late = await desk.offer(limit=timedelta(milliseconds=200))
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert told == f'"lookup" waited 0.2 s for a free slot, and was not started: 1 call runs. {whose(late)}'
    assert (one.starts, late.results) == (1, [])
    one.ends.set()
    assert [await answered(first), await answered(second)] == [UNITS] * 2
    assert one.starts == 2
    # The second one came before the late one. Its wait is a part of the time that the call has.
    assert one.contexts[1].remaining_seconds() <= LONG.total_seconds() - 0.2
    # The three offers that came, and the slot: no call keeps it, not even the one that never started.
    await until(lambda: allowed(desk) == 4)


async def test_a_call_that_is_over_once_it_is_confirmed_never_starts_and_leaves_its_slot(desk: Desk) -> None:
    one = Held()
    await serve(desk, one.run, desk.another(max_concurrent_tools=1))
    run = await desk.offer()
    # Duale AI says so in place of `start`.
    run.over = "task_ended"
    await until(lambda: run.is_confirmed)
    one.ends.set()
    assert await answered(await desk.offer()) == UNITS
    assert (one.starts, run.results) == (1, [])


async def test_the_calls_that_wait_for_a_slot_start_the_oldest_first_and_one_that_is_stopped_never_does(
    desk: Desk,
) -> None:
    sdk, one = desk.another(max_concurrent_tools=1), Held()
    declare(sdk, one.run)
    await sdk.ask("Work.", task_id=TASK)
    first, stopped, *others = [await desk.offer() for _ in range(5)]
    await until(lambda: others[-1].is_confirmed)
    stopped.say("stop", reason="moved")
    # It has heard it once it no longer names it.
    ids = [run.tool_call_id for run in (first, *others)]
    await until(lambda: beats(desk) and [run.tool_call_id for run in beats(desk)[-1].runs] == ids)
    # A cut takes nobody's turn.
    desk.tool_calls.cut()
    await until(lambda: len(names(desk)) == 2)
    one.ends.set()
    assert [await answered(run) for run in (first, *others)] == [UNITS] * 4
    assert ([ctx.tool_call_id for ctx in one.contexts], stopped.results) == (ids, [])


async def test_the_calls_that_wait_for_a_slot_start_once_the_sdk_with_the_fewest_has_left(desk: Desk) -> None:
    sdk, one = desk.another(max_concurrent_tools=5), Held()
    declare(sdk, one.run)
    await sdk.ask("Work.", task_id=TASK)
    small = desk.another(agent_id="invoice-desk", max_concurrent_tools=1)
    await serve(desk, sdk=small)
    _, waits = await desk.offer(), await desk.offer()
    await until(lambda: waits.is_confirmed and one.starts == 1)
    # No slot is free. The host hears this one after the last `start`.
    assert await answered(await desk.offer(agent_id="invoice-desk")) == release(may_have_acted=False)
    await small.close()
    await until(lambda: one.starts == 2)
    one.ends.set()


async def test_an_offer_for_one_task_alone_takes_a_slot_as_any_other(desk: Desk) -> None:
    sdk, one = desk.another(max_concurrent_tools=2), Held()
    declare(sdk, one.run)
    await sdk.ask("Work.", task_id=TASK)
    await until(lambda: allowed(desk) == 2)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    assert allowed(desk) == 2
    one.ends.set()
    await answered(run)
    await until(lambda: allowed(desk) == 3)


async def test_an_offer_for_one_task_that_crosses_the_end_of_its_functions_costs_no_slot(desk: Desk) -> None:
    leaves, stays = (desk.another(max_concurrent_tools=2) for _ in range(2))
    for sdk, task_id in ((leaves, TASK), (stays, OTHER_TASK)):
        declare(sdk, units)
        await sdk.ask("Work.", task_id=task_id)
    [link] = desk.tool_calls.links
    earlier = dict(link.registrations)
    await leaves.close()
    # It left before Duale AI heard of the end.
    await until(lambda: len(link.registrations) == 1)
    link.registrations = earlier
    assert await answered(await desk.offer()) == release(may_have_acted=False)
    await until(lambda: allowed(desk) == 3)


async def test_what_did_not_start_when_the_sdk_closes_goes_back_as_never_started(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, close=_SOON)) as desk:
        sdk, one = desk.another(max_concurrent_tools=1), Held()
        declare(sdk, one.run)
        await sdk.ask("Work.", task_id=TASK)
        first, waits = await desk.offer(), await desk.offer()
        await until(lambda: waits.is_confirmed and one.starts == 1)
        await sdk.close()
        assert (first.results, waits.results) == ([release(may_have_acted=True)], [release(may_have_acted=False)])
        assert one.starts == 1
        [told] = desk.problems()
        assert told.getMessage() == f'"lookup" released the call: this host stops. {whose(first)}'


async def test_what_goes_back_when_an_sdk_closes_keeps_no_slot_of_the_others(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, close=_SOON)) as desk:
        await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
        sdk, one = desk.another(max_concurrent_tools=1), Held()
        declare(sdk, one.run)
        await sdk.ask("Work.", task_id=TASK)
        _, waits = await desk.offer(), await desk.offer()
        await until(lambda: waits.is_confirmed and one.starts == 1)
        await sdk.close()
        assert waits.results == [release(may_have_acted=False)]
        # The two offers that came, and every slot.
        await until(lambda: allowed(desk) == 102)


async def test_a_call_that_starts_while_the_sdk_closes_reads_the_second_that_is_left(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # A heartbeat then comes only when Duale AI asks for one.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        sdk, one = desk.another(max_concurrent_tools=1), Held()
        declare(sdk, one.run)
        await sdk.ask("Work.", task_id=TASK)
        first, waits = await desk.offer(), await desk.offer()
        await until(lambda: waits.is_confirmed and one.starts == 1)
        before = len(beats(desk))
        waits.link.say({"type": "heartbeat_request"})
        # The host heard by then that the second call can start.
        await until(lambda: len(beats(desk)) > before)
        closing = asyncio.create_task(sdk.close())
        await until(lambda: one.contexts[0].remaining_seconds() <= 1)
        one.ends.set()
        await closing
        assert (first.results, waits.results) == ([UNITS], [UNITS])
        assert one.contexts[1].remaining_seconds() <= 1


async def test_a_start_that_comes_after_the_sdk_closes_starts_nothing(desk: Desk) -> None:
    one = Held()
    served = await serve(desk, one.run)
    desk.tool_calls.lost["start"] = 1
    run = await desk.offer()
    await until(lambda: run.is_confirmed)
    closing = asyncio.create_task(desk.sdk.close())
    # The next connection names the call, and Duale AI says again that it can start.
    desk.tool_calls.cut()
    await asyncio.gather(closing, served)
    assert (run.results, one.starts) == ([release(may_have_acted=False)], 0)


async def test_two_sdks_with_one_token_share_the_smallest_number_of_slots(desk: Desk) -> None:
    await serve(desk, sdk=desk.another(agent_id="invoice-desk", max_concurrent_tools=5))
    await until(lambda: allowed(desk) == 5)
    small = desk.another(agent_id="contract-desk", max_concurrent_tools=2)
    served = await serve(desk, sdk=small)
    await until(lambda: allowed(desk) == 2)
    await serve(desk)
    said = [re.sub(".*: ", "", line) for line in desk.lines()]
    assert said == [f"lookup (60 s). Up to {most} calls at once." for most in (5, 2, 2)]
    await small.close()
    await served
    await until(lambda: allowed(desk) == 5)


@pytest.mark.parametrize("plain", [True, False])
async def test_a_function_that_goes_on_after_the_end_of_its_call_keeps_its_slot_and_duale_ai_hears_of_it_no_more(
    desk: Desk, *, plain: bool
) -> None:
    stubborn, thread_ends = Held(), threading.Event()
    stubborn.ignores_the_cancellation = True

    def lookup() -> str:
        stubborn.starts += 1
        thread_ends.wait(10)
        return "3 units"

    await serve(desk, lookup if plain else stubborn.run, desk.another(max_concurrent_tools=1))
    run = await desk.offer()
    await until(lambda: stubborn.starts == 1)
    run.say("stop", reason="task_ended")
    before = len(beats(desk))
    await until(lambda: len(beats(desk)) > before + 1)
    # The one offer that came, and no free slot.
    assert (beats(desk)[-1].runs, allowed(desk)) == ([], 1)
    # Another one that was on its way finds none either, and frees none.
    assert await answered(await desk.offer()) == release(may_have_acted=False)
    await until(lambda: allowed(desk) == 2)
    stubborn.ends.set()
    thread_ends.set()
    await until(lambda: allowed(desk) == 3)
    assert await answered(await desk.offer()) == UNITS
    assert run.results == []
    [told] = desk.lines(logging.WARNING)
    end = re.escape(whose(run))
    assert re.fullmatch(rf'"lookup" ended after \d+\.\d s, for nothing: its Task had ended\. {end}', told)


async def test_a_function_that_holds_the_event_loop_never_makes_the_host_look_dead_and_gets_no_more_offers(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Long enough for an event loop that nothing holds, on a busy computer too.
    async with a_desk(platform, caplog, hosting(mute=timedelta(milliseconds=500))) as desk:
        holds, releases = threading.Event(), threading.Event()

        async def lookup() -> str:
            holds.set()
            releases.wait(10)
            return "3 units"

        sdk = desk.another()
        declare(sdk, lookup)
        # The functions have an event loop of their own: the one of the test goes on.
        elsewhere = threading.Thread(target=lambda: asyncio.run(sdk.serve_tools()), daemon=True)
        elsewhere.start()
        run = await desk.offer()
        await until(holds.is_set)
        # The one offer that came, and no other one.
        await until(lambda: allowed(desk) == 1)
        before = len(beats(desk))
        await until(lambda: len(beats(desk)) > before + 3)
        assert [(one.tool_call_id, one.run) for one in beats(desk)[-1].runs] == [(run.tool_call_id, 1)]
        assert desk.tool_calls.opened == 1
        [told] = desk.lines(logging.WARNING)
        assert told.startswith("The event loop of serve_tools() does not answer: this host gets no new call until ")
        releases.set()
        assert await answered(run) == UNITS
        await until(lambda: allowed(desk) == 101)
        await sdk.close()
        await until(lambda: not elsewhere.is_alive())


@pytest.mark.parametrize("ends", ["its time limit", "a stop"])
async def test_a_plain_function_whose_call_ends_before_the_event_loop_is_free_never_runs(
    platform: Platform, caplog: pytest.LogCaptureFixture, ends: str
) -> None:
    # A heartbeat then comes only when Duale AI asks for one.
    async with a_desk(platform, caplog, hosting(mute=_SOON, busy=LONG, idle=LONG)) as desk:
        holds, releases, paid = threading.Event(), threading.Event(), []

        async def compute() -> str:
            holds.set()
            releases.wait(10)
            return "3 units"

        sdk = desk.another()
        declare(sdk, compute, name="compute")
        declare(sdk, lambda: paid.append("chair-01"), name="pay")
        elsewhere = threading.Thread(target=lambda: asyncio.run(sdk.serve_tools()), daemon=True)
        elsewhere.start()
        # Both are ready before the first one holds the event loop.
        desk.tool_calls.lost["start"] = 2
        limit = timedelta(seconds=0.5) if ends == "its time limit" else LONG
        first, second = await desk.offer(tool="compute"), await desk.offer(tool="pay", limit=limit)
        await until(lambda: first.is_confirmed and second.is_confirmed)
        first.say("start")
        await until(holds.is_set)
        second.say("start")
        if ends == "a stop":
            second.say("stop", reason="task_ended")
            before = len(beats(desk))
            second.link.say({"type": "heartbeat_request"})
            await until(lambda: len(beats(desk)) > before)
        else:
            await until(lambda: any("gave no answer in 0.5 s" in line for line in desk.lines()))
        releases.set()
        # The two offers that came, and every slot: both functions have ended.
        await until(lambda: allowed(desk) == 102)
        assert paid == []
        await sdk.close()
        await until(lambda: not elsewhere.is_alive())


async def test_an_offer_that_a_busy_event_loop_did_not_take_before_a_cut_is_forgotten(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # A heartbeat then comes only when Duale AI asks for one.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        loops, releases = [], threading.Event()

        async def compute() -> str:
            loops.append(asyncio.get_running_loop())
            releases.wait(10)
            return "3 units"

        async def beat() -> ToolHostHeartbeat:
            before = len(beats(desk))
            desk.tool_calls.links[0].say({"type": "heartbeat_request"})
            await until(lambda: len(beats(desk)) > before)
            return beats(desk)[-1]

        sdk = desk.another()
        declare(sdk, compute)
        elsewhere = threading.Thread(target=lambda: asyncio.run(sdk.serve_tools()), daemon=True)
        elsewhere.start()
        busy = await desk.offer()
        await until(lambda: loops)
        offered = await desk.offer()
        # What the host says after it proves that it heard the offer.
        await beat()
        platform.intercept(lambda one: OuterReply(503) if one.path == BRIDGE else None)
        platform.tool_calls.cut()
        await until(lambda: any(" was cut: " in line for line in desk.lines(logging.DEBUG)))
        releases.set()
        # The event loop did all that waited there before this, and no other connection is open yet.
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loops[0]))
        platform.intercept(lambda _: None)
        assert await answered(busy) == UNITS
        # The contract: Duale AI offers a run that this message does not name to any host again.
        [_, hello] = desk.tool_calls.said(ToolHostHello)
        assert [one.tool_call_id for one in hello.runs] == [busy.tool_call_id]
        assert (offered.is_confirmed, offered.results) == (False, [])
        # It keeps no slot either, and no heartbeat names it.
        assert (await beat()).runs == []
        assert allowed(desk) == 100
        await sdk.close()
        await until(lambda: not elsewhere.is_alive())


async def test_an_offer_that_a_busy_event_loop_did_not_take_before_the_next_connection_keeps_no_slot(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Without the heartbeats, which also ask the event loop to answer: the second offer itself finds it busy.
    async with a_desk(platform, caplog, hosting(mute=_SOON, busy=LONG, idle=LONG)) as desk:
        holds, releases = threading.Event(), threading.Event()

        async def lookup() -> str:
            holds.set()
            releases.wait(10)
            return "3 units"

        sdk = desk.another()
        declare(sdk, lookup)
        elsewhere = threading.Thread(target=lambda: asyncio.run(sdk.serve_tools()), daemon=True)
        elsewhere.start()
        runs = await desk.offer()
        await until(holds.is_set)
        offered = await desk.offer()
        # The host heard it, and the event loop did not answer.
        await until(lambda: allowed(desk) == 2)
        desk.tool_calls.cut()
        await until(lambda: len(names(desk)) == 2)
        releases.set()
        assert await answered(runs) == UNITS
        await until(lambda: allowed(desk) == 100)
        assert (offered.is_confirmed, offered.results) == (False, [])
        await sdk.close()
        await until(lambda: not elsewhere.is_alive())


async def test_an_sdk_that_closes_while_its_event_loop_is_busy_leaves_the_slots_of_the_host_to_the_others(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Without the heartbeats, which also ask the event loop to answer: the second offer itself finds it busy.
    async with a_desk(platform, caplog, replace(hosting(mute=_SOON, busy=LONG, idle=LONG), close=_SOON)) as desk:
        await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
        holds, releases = threading.Event(), threading.Event()

        async def lookup() -> str:
            holds.set()
            releases.wait(10)
            return "3 units"

        sdk = desk.another()
        declare(sdk, lookup)
        elsewhere = threading.Thread(target=lambda: asyncio.run(sdk.serve_tools()), daemon=True)
        elsewhere.start()
        runs = await desk.offer()
        await until(holds.is_set)
        waits = await desk.offer()
        # The two offers that came, and no other one while the event loop does not answer.
        await until(lambda: allowed(desk) == 2)
        await sdk.close()
        assert await answered(runs) == release(may_have_acted=True)
        assert await answered(waits) == release(may_have_acted=False)
        # The function still runs: it alone keeps its slot, until its end.
        await until(lambda: allowed(desk) == 101)
        releases.set()
        await until(lambda: allowed(desk) == 102)
        await until(lambda: not elsewhere.is_alive())


def leave_a_function_in_a_closed_loop(desk: Desk, here: asyncio.AbstractEventLoop) -> None:
    """What old code does: `asyncio.run()` would cancel the function before it closes its loop."""
    sdk, one = sdk_on(desk.platform, CLOSING, agent_id="stock-desk"), Held()
    declare(sdk, one.run)

    async def work() -> None:
        await sdk.ask("Work.", task_id=TASK)
        # The platform lives in the event loop of the test.
        asyncio.run_coroutine_threadsafe(desk.offer(), here)
        await until(lambda: one.starts == 1)

    loop = asyncio.new_event_loop()
    loop.run_until_complete(work())
    loop.close()


# What stayed in that loop.
@pytest.mark.filterwarnings("ignore:Exception ignored in:pytest.PytestUnraisableExceptionWarning")
async def test_a_function_whose_event_loop_was_closed_by_hand_keeps_no_slot(desk: Desk) -> None:
    await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
    await asyncio.to_thread(leave_a_function_in_a_closed_loop, desk, asyncio.get_running_loop())
    # The one offer that came, and every slot.
    await until(lambda: allowed(desk) == 101)
    # Python names the function when it finds it: here, and not in the log of a later test.
    gc.collect()


async def test_a_function_whose_start_comes_after_its_time_limit_never_runs(desk: Desk) -> None:
    one = Held()
    await serve(desk, one.run)
    # A slot is free all the same.
    await desk.offer()
    await until(lambda: one.starts == 1)
    desk.tool_calls.lost["start"] = 1
    run = await desk.offer(limit=timedelta(milliseconds=100))
    await until(lambda: run.is_confirmed)
    await asyncio.sleep(0.15)
    run.say("start")
    await until(desk.problems)
    line = f'"lookup" was not started: its time limit of 0.1 s had passed. {whose(run)}'
    assert (desk.lines(logging.WARNING), one.starts) == ([line], 1)
    one.ends.set()


# Time limits


async def test_a_function_that_is_late_is_cancelled_and_nothing_leaves(desk: Desk) -> None:
    one = Held()
    await serve(desk, one.run)
    run = await desk.offer(limit=timedelta(milliseconds=200))
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert told == f'"lookup" gave no answer in 0.2 s, and was cancelled. {whose(run)}'
    assert (one.cancelled, one.contexts[0].remaining_seconds()) == (1, 0)
    assert run.results == []


async def test_a_function_that_cleans_up_after_its_time_limit_is_not_cancelled_again(desk: Desk) -> None:
    late, other, _ = await two_calls(desk)
    late.ignores_the_cancellation = True
    run = await desk.offer({"which": "short"}, limit=timedelta(milliseconds=200))
    await until(lambda: late.cancelled == 1)
    # The clock of Duale AI comes a moment later. By the answer after it, the host has heard it.
    run.say("stop", reason="time_limit")
    other.ends.set()
    assert await answered(await desk.offer({"which": "long"})) == UNITS
    late.ends.set()
    await until(lambda: allowed(desk) == 102)
    assert (late.cancelled, run.results) == (1, [])
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert told == f'"lookup" gave no answer in 0.2 s, and was cancelled. {whose(run)}'


async def test_a_function_that_is_late_by_the_clock_of_duale_ai_is_told_as_late(desk: Desk) -> None:
    one = Held()
    await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    run.say("stop", reason="time_limit")
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert told == f'"lookup" gave no answer in 60 s, and was cancelled. {whose(run)}'
    assert run.results == []


async def test_a_function_that_is_late_by_both_clocks_is_told_once_it_ends(desk: Desk) -> None:
    one = Held()
    one.ignores_the_cancellation = True
    await serve(desk, one.run)
    run = await desk.offer(limit=timedelta(milliseconds=500))
    await until(lambda: one.starts == 1)
    run.say("stop", reason="time_limit")
    await until(lambda: one.cancelled == 1)
    # The clock of the host comes a moment later.
    await asyncio.sleep(0.6)
    one.ends.set()
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert told == f'"lookup" gave no answer in 0.5 s, and was cancelled. {whose(run)}'


async def test_a_function_that_is_late_does_not_hold_the_end_of_the_host(desk: Desk) -> None:
    one = Held()
    one.ignores_the_cancellation = True
    served = await serve(desk, one.run)
    await desk.offer(limit=timedelta(milliseconds=200))
    await until(lambda: one.cancelled == 1)
    signal.raise_signal(signal.SIGTERM)
    await until(served.done)
    one.ends.set()


async def test_a_plain_function_that_is_late_goes_on_and_keeps_its_slot(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(mute=timedelta(milliseconds=20))) as desk:
        started, ends = list[str](), threading.Event()

        def lookup(which: str) -> str:
            started.append(which)
            ends.wait(10)
            if which == "failure":
                raise ConnectionError("the stock did not answer")
            return "3 units"

        # Not `serve_tools()`: it would also tell each moment of 20 ms in which this event loop is busy.
        sdk = desk.another(max_concurrent_tools=2)
        declare(sdk, lookup)
        await sdk.ask("Work.", task_id=TASK)
        runs = [await desk.offer({"which": one}) for one in ("failure", "value")]
        # A thread can start late: no short limit waits for it.
        await until(lambda: len(started) == 2)
        for run in runs:
            run.say("stop", reason="time_limit")
        await until(lambda: len(desk.problems()) == 2)
        assert sorted(desk.lines(logging.WARNING)) == sorted(
            f'"lookup" gave no answer in 60 s, and still runs: it keeps 1 of 2 slots. {whose(run)}' for run in runs
        )
        assert allowed(desk) == 2
        ends.set()
        # Why it was late: for whoever looks.
        await until(lambda: any(one.exc_info for one in desk.log.records))
        [late] = [one for one in desk.log.records if one.exc_info]
        assert late.levelname == "DEBUG"
        assert late.exc_info
        assert str(late.exc_info[1]) == "the stock did not answer"
        # This answer comes after all that the host said of them.
        await until(lambda: allowed(desk) == 4)
        assert await answered(await desk.offer({"which": "value"})) == UNITS
        assert [run.results for run in runs] == [[], []]


async def test_a_function_that_goes_on_after_its_task_and_its_time_limit_is_told_as_late(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(mute=timedelta(milliseconds=20))) as desk:
        starts, ends = threading.Event(), threading.Event()

        def lookup() -> None:
            starts.set()
            ends.wait(10)

        declare(desk.sdk, lookup)
        await desk.sdk.ask("Work.", task_id=TASK)
        run = await desk.offer(limit=timedelta(milliseconds=500))
        await until(starts.is_set)
        await desk.end()
        await until(desk.problems)
        line = f'"lookup" gave no answer in 0.5 s, and still runs: it keeps 1 of 100 slots. {whose(run)}'
        assert desk.lines(logging.WARNING) == [line]
        ends.set()


# Cuts


@pytest.mark.parametrize("lost", ["start", "receipt", "nothing"])
async def test_a_call_runs_once_and_answers_once_whatever_is_lost_on_the_way(desk: Desk, lost: str) -> None:
    one = Held()
    await serve(desk, one.run)
    desk.tool_calls.lost[lost] = 1
    run = await desk.offer()
    await until(lambda: run.is_confirmed)
    if lost == "nothing":
        await until(lambda: one.starts == 1)
    if lost == "receipt":
        # This one ends before the cut, the others after it.
        one.ends.set()
        await until(lambda: run.results)
    desk.tool_calls.cut()
    await until(lambda: len(desk.tool_calls.said(ToolHostHello)) == 2 and one.starts == 1)
    # By this answer, the host has heard all that Duale AI says again of the call.
    assert await answered(await desk.offer(tool="refund")) == release(may_have_acted=False)
    one.ends.set()
    await until(lambda: any(line.startswith('"lookup" answered in ') for line in desk.lines()))
    # Sent again on the next connection, until its receipt.
    assert (one.starts, run.results) == (1, [UNITS] * (2 if lost == "receipt" else 1))
    await desk.close()
    # A second connection is no event for a person.
    assert not desk.problems()


async def test_a_result_that_comes_while_nothing_is_connected_leaves_with_the_next_connection(desk: Desk) -> None:
    one = Held()
    await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    away = refusing(desk.platform, CUT)
    desk.tool_calls.cut()
    # From here on, the host knows it.
    await until(lambda: away)
    one.ends.set()
    await until(lambda: len(away) > 3)
    assert run.results == []
    desk.platform.intercept(lambda _: None)
    assert await answered(run) == UNITS
    # Until its receipt, Duale AI must know that this host has the run.
    named = [(one.tool_call_id, one.run) for one in desk.tool_calls.said(ToolHostHello)[-1].runs]
    assert named == [(run.tool_call_id, 1)]
    # Its slot is free.
    await until(lambda: allowed(desk) == 100)
    # By this answer, the host has heard the `start` that Duale AI said again: no result had come.
    assert await answered(await desk.offer(tool="refund")) == release(may_have_acted=False)
    assert one.starts == 1


async def test_a_connection_that_duale_ai_replaces_works_until_the_next_one_is_ready_and_nobody_notices(
    desk: Desk,
) -> None:
    one = Held()
    declare(desk.sdk, units, name="refund")
    await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    opens, before = asyncio.Event(), desk.platform.sockets

    async def slowly(outer: OuterRequest) -> OuterAnswer:
        if outer.is_websocket:
            await opens.wait()
        return None

    desk.platform.intercept(slowly)
    desk.tool_calls.links[0].say({"type": "closed", "registration": None, "problem": None})
    await until(lambda: desk.platform.sockets > before)
    assert await answered(await desk.offer(tool="refund")) == UNITS
    opens.set()
    await until(lambda: len(desk.tool_calls.said(ToolHostHello)) == 2 and len(desk.tool_calls.links) == 1)
    order = [(link, kind) for (link, _), kind in zip(desk.tool_calls.log, desk.tool_calls.kinds, strict=True)]
    signs = [one for one in order if one[1] in ("opened", "hello", "ended")]
    assert signs[:3] == [(1, "opened"), (1, "hello"), (2, "opened")]
    assert sorted(signs[3:]) == [(1, "ended"), (2, "hello")]
    one.ends.set()
    assert await answered(run) == UNITS
    assert one.starts == 1
    await desk.close()
    assert not desk.problems()


async def test_a_large_result_leaves_in_pieces_with_a_heartbeat_after_every_second_one(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        # Four bytes each, and one before them: a piece ends inside a character.
        text = "x" + "\N{PACKAGE}" * 140_000
        await serve(desk, lambda: text)
        assert await answered(await desk.offer()) == {"type": "success", "output": text}
        # How many calls can start is a short message, which passes between two pieces.
        kinds = [kind for kind in desk.tool_calls.kinds if kind != "slots"]
        sent = kinds[kinds.index("part") : kinds.index("result") + 1]
        assert sent == [*["part", "part", "heartbeat"] * 4, "part", "part", "result"]


@pytest.mark.parametrize(("size", "pieces"), [(61_440, 0), (61_441, 2), (122_880, 3), (122_881, 3)])
async def test_a_message_travels_whole_up_to_61440_bytes_and_a_longer_one_in_pieces_of_this_size(
    desk: Desk, size: int, pieces: int
) -> None:
    # The contract: a shorter piece ends a message, and an empty one does when the length is a multiple.
    length, given = 0, list[str]()

    def lookup(text: str) -> str:
        given.append(text)
        return "x" * length

    async def travel(text: str) -> tuple[int, int]:
        """Give the bytes of an offer, and those of the result."""
        run = await desk.offer({"text": text})
        there = link.said_bytes
        assert await answered(run) == {"type": "success", "output": "x" * length}
        back = [size for one, size in zip(calls.written, calls.sizes, strict=True) if one["type"] == "result"]
        return there, back[-1]

    await serve(desk, lookup)
    calls = desk.tool_calls
    [link] = calls.links
    offer, result = await travel("")
    length, text = size - result, "y" * (size - offer)
    assert await travel(text) == (size, size)
    assert given[-1] == text
    assert calls.kinds.count("part") == pieces


async def test_a_short_message_of_duale_ai_is_heard_between_two_pieces_of_a_long_one(
    platform: Platform, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Duale AI alone asks for a heartbeat.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        given, held = list[str](), list[str | bytes]()

        def lookup(text: str) -> str:
            given.append(text)
            return "3 units"

        await serve(desk, lookup)
        [link] = desk.tool_calls.links
        # Four bytes each, and one before them: a piece ends inside a character.
        text = "x" + "\N{PACKAGE}" * 50_000
        with monkeypatch.context() as holding:
            holding.setattr(link, "send", held.append)
            run = await desk.offer({"text": text})
        first, *others = held
        link.send(first)
        link.say({"type": "heartbeat_request"})
        await until(lambda: beats(desk))
        assert given == []
        for piece in others:
            link.send(piece)
        assert await answered(run) == UNITS
        assert given == [text]


async def test_a_large_result_waits_for_the_answer_to_its_last_heartbeat_or_to_a_later_one(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Duale AI alone asks for one.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        text = "x" * 500_000

        def lookup(which: str) -> str:
            return text if which == "large" else "3 units"

        await serve(desk, lookup)
        [link] = desk.tool_calls.links
        link.say({"type": "heartbeat_request"})
        await until(lambda: beats(desk))
        desk.tool_calls.lost["heartbeat"] = 2
        large = await desk.offer({"which": "large"})
        await until(lambda: len(beats(desk)) == 3)
        # The answer to an earlier one lets nothing go.
        link.say({"type": "heartbeat", "number": beats(desk)[1].number, "open_circuits": []})
        small = await desk.offer({"which": "small"})
        # All that could leave has left before this.
        await until(lambda: small.is_confirmed)
        assert (desk.tool_calls.kinds.count("part"), large.results) == (4, [])
        gone = await desk.offer({"which": "small"})
        # Its value waits for its turn, as all the others.
        await until(lambda: allowed(desk) == 103)
        gone.say("stop", reason="task_ended")
        link.say({"type": "heartbeat_request"})
        assert [await answered(large), await answered(small)] == [{"type": "success", "output": text}, UNITS]
        # What no longer counts leaves its turn to what comes after it.
        assert await answered(await desk.offer({"which": "small"})) == UNITS
        assert (gone.results, desk.tool_calls.opened) == ([], 1)


async def test_the_next_heartbeat_of_the_host_itself_lets_a_large_result_go_when_an_answer_is_lost(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=timedelta(milliseconds=300), idle=LONG)) as desk:
        text = "x" * 500_000
        await serve(desk, lambda: text)
        desk.tool_calls.lost["heartbeat"] = 2
        assert await answered(await desk.offer()) == {"type": "success", "output": text}


async def test_heartbeats_that_name_many_calls_never_break_a_large_result_in_two(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=timedelta(milliseconds=50), idle=LONG)) as desk:
        many, text = Held(), "x" * 500_000

        async def lookup(which: str, ctx: ToolContext) -> str:
            return text if which == "large" else await many.run(ctx)

        await serve(desk, lookup, desk.another(max_concurrent_tools=2_000))
        # Their names take more than one piece.
        runs = [await desk.offer({"which": "small"}) for _ in range(1_600)]
        await until(lambda: many.starts == len(runs))
        await until(lambda: any(len(one.runs) == len(runs) for one in beats(desk)))
        assert await answered(await desk.offer({"which": "large"})) == {"type": "success", "output": text}
        many.ends.set()
        await until(lambda: all(run.results == [UNITS] for run in runs))
        assert desk.tool_calls.opened == 1
        numbers = [one.number for one in beats(desk)]
        assert numbers == sorted(set(numbers))


async def test_a_heartbeat_with_the_names_of_many_calls_brings_no_other_one(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Duale AI alone asks for one.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        many = Held()
        await serve(desk, many.run, desk.another(max_concurrent_tools=2_000))
        # Their names take more than two pieces.
        runs = [await desk.offer() for _ in range(1_400)]
        await until(lambda: many.starts == len(runs))
        [link] = desk.tool_calls.links
        link.say({"type": "heartbeat_request"})
        await until(lambda: beats(desk))
        # All that left behind it has come before this.
        many.ends.set()
        await until(lambda: all(run.results == [UNITS] for run in runs))
        assert (len(beats(desk)), desk.tool_calls.kinds.count("part")) == (1, 3)


async def test_the_number_of_a_heartbeat_that_waits_never_goes_back(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Duale AI alone asks for one.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        many, text = Held(), "x" * 500_000

        async def lookup(which: str, ctx: ToolContext) -> str:
            return text if which == "large" else await many.run(ctx)

        await serve(desk, lookup, desk.another(max_concurrent_tools=2_000))
        [link] = desk.tool_calls.links
        desk.tool_calls.lost["heartbeat"] = 2
        large = await desk.offer({"which": "large"})
        await until(lambda: beats(desk))
        # The rest of the result waits. So does a heartbeat that names all of these, and the next one, short, does not.
        runs = [await desk.offer({"which": "small"}) for _ in range(800)]
        await until(lambda: many.starts == len(runs))
        link.say({"type": "heartbeat_request"})
        for run in runs:
            run.say("stop", reason="task_ended")
        link.say({"type": "heartbeat_request"})
        assert await answered(large) == {"type": "success", "output": text}
        # It comes after all that waited.
        many.ends.set()
        assert await answered(await desk.offer({"which": "small"})) == UNITS
        numbers = [one.number for one in beats(desk)]
        assert numbers == sorted(set(numbers))


async def test_an_sdk_that_leaves_while_its_functions_wait_to_be_registered_is_registered_no_more(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG)) as desk:
        text = "x" * 500_000
        await serve(desk, lambda: text)
        desk.tool_calls.lost["heartbeat"] = 2
        run = await desk.offer()
        await until(lambda: beats(desk))
        [link] = desk.tool_calls.links
        # The offer that came, and the 100 slots that are free again.
        await until(lambda: allowed(desk) == 101)
        # The rest of the result waits, and so does the long list of the other SDK, which has 2 slots.
        other = desk.another(agent_id="invoice-desk", max_concurrent_tools=2)
        for number in range(70):
            other.tool(name=f"lookup_{number}", description="x" * 1_000, timeout=LONG)(units)
        asked = asyncio.create_task(other.ask("Work.", task_id="order-1043"))
        await until(lambda: allowed(desk) == 3)
        asked.cancel()
        assert isinstance(await settled(asked), asyncio.CancelledError)
        await until(lambda: allowed(desk) == 101)
        link.say({"type": "heartbeat_request"})
        assert await answered(run) == {"type": "success", "output": text}
        await until(lambda: "unregister" in desk.tool_calls.kinds)
        kinds = [kind for kind in desk.tool_calls.kinds if kind.endswith("register")]
        assert (kinds, desk.tool_calls.registered) == (["register", "unregister"], 1)


async def test_a_host_that_leaves_while_a_large_result_waits_takes_its_functions_back_first(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG, receipts=_SOON)) as desk:
        served = await serve(desk, lambda: "x" * 500_000)
        desk.tool_calls.lost["heartbeat"] = 2
        run = await desk.offer()
        await until(lambda: beats(desk))
        # The long list of a caller that gave up waits behind the result.
        other = desk.another(agent_id="invoice-desk", max_concurrent_tools=2)
        for number in range(70):
            other.tool(name=f"lookup_{number}", description="x" * 1_000, timeout=LONG)(units)
        asked = asyncio.create_task(other.ask("Work.", task_id=OTHER_TASK))
        await until(lambda: allowed(desk) == 3)
        asked.cancel()
        assert isinstance(await settled(asked), asyncio.CancelledError)
        await desk.close()
        await served
        await until(lambda: not desk.tool_calls.links)
        # Another host gets the call now, and not after a silence.
        assert (desk.tool_calls.kinds[-2:], run.results) == (["unregister", "ended"], [])


async def test_functions_that_are_given_up_while_their_long_list_travels_are_registered_no_more(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG, linger=LONG)) as desk:
        for number in range(300):
            desk.sdk.tool(name=f"lookup_{number}", description="x" * 1_000, timeout=LONG)(units)
        desk.tool_calls.lost["heartbeat"] = 2
        asked = asyncio.create_task(desk.sdk.ask("Work.", task_id=TASK))
        # The rest of the list waits for the answer.
        await until(lambda: beats(desk))
        asked.cancel()
        assert isinstance(await settled(asked), asyncio.CancelledError)
        await until(lambda: allowed(desk) == 0)
        desk.tool_calls.links[0].say({"type": "heartbeat_request"})
        await until(lambda: {"register", "unregister"} <= set(desk.tool_calls.kinds))
        assert desk.tool_calls.registered == 0


async def test_a_host_names_its_call_often_on_every_connection_until_the_receipt_and_is_quiet_without_one(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    busy = timedelta(milliseconds=50)
    timing = replace(CLOSING, host=replace(QUICK_HOST, busy=busy, idle=LONG, back_idle=(LONG, LONG), receipts=_SOON))
    async with a_desk(platform, caplog, timing) as desk:
        one = Held()
        await serve(desk, one.run)
        run = await desk.offer()
        await until(lambda: len(beats(desk)) > 2)
        # Without a call, it would now wait for a minute.
        desk.tool_calls.cut()
        await until(lambda: desk.tool_calls.opened == 2)
        before = len(beats(desk))
        await until(lambda: len(beats(desk)) > before)
        one.ends.set()
        assert await answered(run) == UNITS
        await until(lambda: beats(desk)[-1].runs == [])
        before = len(beats(desk))
        await asyncio.sleep(0.2)
        assert len(beats(desk)) == before


def test_a_host_as_customers_have_it_is_never_silent_for_so_long_that_duale_ai_takes_it_for_dead() -> None:
    # The contract: a heartbeat every 3 seconds with a run, and after 10 without a word, another host gets the run.
    # Without a run, one every 20 seconds, and the connection ends after 30.
    waits = TIMING.host
    assert waits.busy <= timedelta(seconds=3)
    assert waits.idle <= timedelta(seconds=20)
    # A dead line ends when a heartbeat has no answer, and the next one opens.
    assert waits.busy + waits.dead_large + max(waits.back_busy) <= timedelta(seconds=10)
    assert waits.dead <= waits.dead_large
    assert waits.idle + waits.dead_large < timedelta(seconds=30)
    assert max(waits.tries) + waits.spread < timedelta(seconds=10)


async def hold_something(desk: Desk, what: str) -> None:
    """Have the host in one state, then answer none of its heartbeats."""
    calls, one = desk.tool_calls, Held()
    if what == "long functions":
        for number in range(70):
            declare_long(desk.sdk, number)
        calls.lost.update(registered=1, heartbeat=1_000)
        asyncio.create_task(settled(desk.sdk.serve_tools()))  # noqa: RUF006 -- it ends with the SDK
        await until(lambda: calls.registered)
        return
    # The names of so many calls make a long heartbeat.
    runs = {"nothing": 0, "a call": 1, "many calls": 800}.get(what)
    await serve(desk, (lambda: "x" * 70_000) if runs is None else one.run, desk.another(max_concurrent_tools=1_000))
    for _ in range(runs or 0):
        await desk.offer()
    await until(lambda: one.starts == (runs or 0))
    calls.lost["receipt"] = 1
    if runs is None:
        # A heartbeat can leave before this result, and has the short time: it gets its answer.
        await answered(await desk.offer())
    calls.lost["heartbeat"] = 1_000


@pytest.mark.parametrize(
    ("state", "wait"),
    [
        ("nothing", "dead"),
        ("a call", "dead"),
        ("many calls", "dead_large"),
        ("a long result", "dead_large"),
        ("long functions", "dead_large"),
    ],
)
async def test_a_connection_that_answers_no_heartbeat_is_left_and_long_messages_give_it_more_time(
    platform: Platform, caplog: pytest.LogCaptureFixture, state: str, wait: str
) -> None:
    # The short one leaves room for a slow computer where the test does not expect it.
    dead = _SOON if wait == "dead" else timedelta(milliseconds=500)
    async with a_desk(platform, caplog, hosting(dead=dead, dead_large=LONG)) as desk:
        await hold_something(desk, state)
        heard = len(beats(desk))
        if wait == "dead_large":
            await until(lambda: len(beats(desk)) > heard)
            await asyncio.sleep(1.5 * dead.total_seconds())
            assert desk.tool_calls.opened == 1
            return
        await until(lambda: desk.tool_calls.opened == 2)
        await until(
            lambda: "The connection to Duale AI was cut: no answer to a heartbeat." in desk.lines(logging.DEBUG)
        )


async def test_long_messages_hold_no_dead_connection_for_ever(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(dead_large=_SOON)) as desk:
        await hold_something(desk, "a long result")
        await until(lambda: desk.tool_calls.opened == 2)


async def test_a_long_result_gives_the_connection_more_time_even_once_nobody_waits_for_it(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # The only heartbeats are those between its pieces, and none has an answer.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG, dead=_SOON, dead_large=LONG)) as desk:
        await serve(desk, lambda: "x" * 700_000)
        desk.tool_calls.lost["heartbeat"] = 1_000
        run = await desk.offer()
        await until(lambda: len(beats(desk)) == 2)
        run.say("stop", reason="task_ended")
        await until(lambda: any("for nothing" in line for line in desk.lines()))
        # The next pieces leave: on a slow line, they hold back the heartbeat behind them.
        [link] = desk.tool_calls.links
        link.say({"type": "heartbeat", "number": beats(desk)[-1].number, "open_circuits": []})
        await until(lambda: len(beats(desk)) == 4)
        await asyncio.sleep(3 * _SOON.total_seconds())
        assert "The connection to Duale AI was cut: no answer to a heartbeat." not in desk.lines(logging.DEBUG)


async def test_a_piece_of_a_long_message_is_a_sign_of_life_as_any_message(
    platform: Platform, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    dead = timedelta(milliseconds=500)

    def lookup(text: str) -> str:
        return text

    # Duale AI alone asks for a heartbeat, and answers none.
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG, dead=dead)) as desk:
        await serve(desk, lookup)
        [link] = desk.tool_calls.links
        desk.tool_calls.lost["heartbeat"] = 1_000
        held = list[str | bytes]()
        with monkeypatch.context() as holding:
            holding.setattr(link, "send", held.append)
            await desk.offer({"text": "x" * 70_000})
        link.say({"type": "heartbeat_request"})
        await until(lambda: beats(desk))
        # Behind a long message on a slow line, the answer comes late.
        link.send(held[0])
        await asyncio.sleep(1.5 * dead.total_seconds())
        assert desk.tool_calls.opened == 1
        link.say({"type": "heartbeat_request"})
        await until(lambda: desk.tool_calls.opened == 2)


async def test_the_first_functions_on_a_connection_that_waited_find_at_once_that_it_is_dead(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    # Every heartbeat but those that the test loses has its answer long before.
    dead = timedelta(milliseconds=500)
    async with a_desk(platform, caplog, hosting(idle=LONG, linger=LONG, dead=dead)) as desk:
        declare(desk.sdk, units)
        await desk.sdk.ask("Work.", task_id=TASK)
        await desk.end()
        # The next heartbeat of a host at rest then comes in a minute.
        await until(lambda: allowed(desk) == 0 and beats(desk))
        desk.tool_calls.lost.update(registered=1, heartbeat=1_000)
        await desk.sdk.ask("Work.", task_id=OTHER_TASK)
        assert desk.tool_calls.opened > 1


async def test_one_task_after_another_asks_duale_ai_for_no_sign_of_life(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(busy=LONG, idle=LONG, linger=LONG)) as desk:
        declare(desk.sdk, units)
        for number in range(2_000, 2_003):
            await desk.sdk.ask("Work.", task_id=f"order-{number}")
            await desk.end(f"order-{number}")
            await until(lambda: allowed(desk) == 0)
        assert (desk.tool_calls.opened, beats(desk)) == (1, [])


async def test_a_host_whose_functions_wait_to_be_accepted_gives_signs_of_life_as_often_as_with_a_call(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(idle=LONG)) as desk:
        await serve(desk)
        desk.tool_calls.lost["registered"] = 1
        waits = asyncio.create_task(serve(desk, sdk=desk.another(agent_id="invoice-desk")))
        before = len(beats(desk))
        await until(lambda: len(beats(desk)) > before + 2)
        desk.tool_calls.cut()
        await waits


async def test_a_host_goes_on_after_the_time_that_its_functions_had_to_be_accepted(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(accept=timedelta(seconds=1))) as desk:
        served = await serve(desk)
        await asyncio.sleep(1)
        assert await answered(await desk.offer()) == UNITS
        assert not served.done()


@pytest.mark.parametrize(("ends", "seconds"), [("a signal", 8), ("close()", 20)])
async def test_the_functions_that_run_have_the_seconds_of_the_readme_to_finish(
    platform: Platform, caplog: pytest.LogCaptureFixture, ends: str, seconds: int
) -> None:
    async with a_desk(platform, caplog, TIMING) as desk:
        one = Held()
        served = await serve(desk, one.run)
        run = await desk.offer()
        await until(lambda: one.starts == 1)
        if ends == "a signal":
            signal.raise_signal(signal.SIGTERM)
        closing = served if ends == "a signal" else asyncio.create_task(desk.sdk.close())
        # The function reads them too. It had a minute.
        await until(lambda: one.contexts[0].remaining_seconds() < 40)
        left = one.contexts[0].remaining_seconds()
        one.ends.set()
        await asyncio.gather(closing, served)
        assert seconds - 2 < left <= seconds
        assert run.results == [UNITS]


async def test_functions_that_come_after_a_cut_do_not_wait_for_an_idle_host_to_come_back(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    timing = replace(CLOSING, host=replace(QUICK_HOST, back_idle=(LONG, LONG)))
    async with a_desk(platform, caplog, timing) as desk:
        await serve(desk)
        desk.tool_calls.cut()
        await until(lambda: "The connection to Duale AI was cut: WebSocket code 1006." in desk.lines(logging.DEBUG))
        await serve(desk, sdk=desk.another(agent_id="invoice-desk"))
        assert await answered(await desk.offer()) == UNITS


async def test_duale_ai_can_ask_for_a_heartbeat_at_once(platform: Platform, caplog: pytest.LogCaptureFixture) -> None:
    async with a_desk(platform, caplog, hosting(idle=LONG)) as desk:
        await serve(desk)
        desk.tool_calls.links[0].say({"type": "heartbeat_request"})
        await until(lambda: len(beats(desk)) == 1)


async def test_the_end_of_a_task_cancels_its_functions_and_leaves_those_of_the_others(desk: Desk) -> None:
    ends, goes_on = Held(), Held()

    async def lookup(ctx: ToolContext) -> str:
        return await (ends if ctx.task_id == TASK else goes_on).run(ctx)

    declare(desk.sdk, lookup)
    runs = []
    for task_id in (TASK, OTHER_TASK):
        await desk.sdk.ask("Work.", task_id=task_id)
        runs.append(await desk.offer(task_id=task_id))
    await until(lambda: ends.starts + goes_on.starts == 2)
    # Duale AI did not stop the call itself.
    await desk.end(TASK)
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert told.endswith(f" s, for nothing: its Task had ended. {whose(runs[0])}")
    goes_on.ends.set()
    assert await answered(runs[1]) == UNITS
    assert (ends.cancelled, goes_on.cancelled, runs[0].results) == (1, 0, [])


async def test_a_host_keeps_nothing_of_a_call_that_is_over(desk: Desk) -> None:
    await serve(desk)
    for _ in range(20):
        await answered(await desk.offer({}))
    # The host heard every receipt by then.
    before = len(beats(desk))
    desk.tool_calls.links[0].say({"type": "heartbeat_request"})
    await until(lambda: len(beats(desk)) > before)
    gc.collect()
    assert [one for one in gc.get_objects() if isinstance(one, ToolHostOffer)] == []


async def test_the_receipt_of_a_result_can_come_after_the_end_of_its_task(desk: Desk) -> None:
    declare(desk.sdk, units)
    await desk.sdk.ask("Work.", task_id=TASK)
    desk.tool_calls.lost["receipt"] = 1
    run = await desk.offer()
    await answered(run)
    await desk.end()
    before = len(beats(desk))
    desk.tool_calls.links[0].say({"type": "heartbeat_request"})
    # The host heard the end by then.
    await until(lambda: len(beats(desk)) > before)
    run.say("receipt", refused_because=None)
    await until(lambda: not desk.tool_calls.links)
    await until(desk.lines)
    [told] = desk.lines()
    assert re.fullmatch(rf'"lookup" answered in \d+\.\d s\. {re.escape(whose(run))}', told)


@pytest.mark.parametrize("is_told", ["by a stop", "in its receipt"])
@pytest.mark.parametrize(
    ("reason", "says"),
    [
        ("task_ended", ", for nothing: its Task had ended."),
        # Duale AI can have counted it, and forgotten the run since.
        ("unknown", ", and Duale AI did not say whether its answer counted."),
    ],
)
async def test_a_value_that_duale_ai_refuses_is_told_as_work_for_nothing_unless_it_can_have_counted(
    desk: Desk, reason: str, says: str, is_told: str
) -> None:
    one = Held()
    await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    if is_told == "in its receipt":
        run.over = reason
        one.ends.set()
    else:
        desk.tool_calls.lost["receipt"] = 1
        one.ends.set()
        await until(lambda: run.results)
        run.say("stop", reason=reason)
    await until(desk.problems)
    [told] = desk.lines(logging.WARNING)
    assert re.fullmatch(rf'"lookup" ended after \d+\.\d s{re.escape(f"{says} {whose(run)}")}', told)


# When another host has the call


async def test_a_value_that_comes_after_the_call_moved_still_leaves(desk: Desk) -> None:
    one = Held()
    one.ignores_the_cancellation = True
    await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    run.say("stop", reason="moved")
    await until(lambda: one.cancelled == 1)
    one.ends.set()
    assert await answered(run) == UNITS
    # It came first, and the receipt says that it counted.
    await until(lambda: len(desk.lines()) == 2)
    assert re.fullmatch(rf'"lookup" answered in \d+\.\d s\. {re.escape(whose(run))}', desk.lines()[1])


async def test_a_value_that_left_before_the_call_moved_leaves_again_until_its_receipt(desk: Desk) -> None:
    await serve(desk)
    desk.tool_calls.lost["receipt"] = 1
    run = await desk.offer()
    assert await answered(run) == UNITS
    run.say("stop", reason="moved")
    # By this answer, the host has heard it.
    assert await answered(await desk.offer()) == UNITS
    desk.tool_calls.cut()
    await until(lambda: run.results == [UNITS] * 2)


async def test_a_call_that_comes_back_while_its_earlier_run_goes_on_is_a_run_of_its_own(desk: Desk) -> None:
    earlier, later = Held(), Held()
    earlier.ignores_the_cancellation = True

    async def lookup(ctx: ToolContext) -> str:
        return await (later if earlier.starts else earlier).run(ctx)

    await serve(desk, lookup)
    run = await desk.offer()
    await until(lambda: earlier.starts == 1)
    run.say("stop", reason="moved")
    again = await desk.offer(tool_call_id=run.tool_call_id, number=2)
    await until(lambda: later.starts == 1)
    earlier.ends.set()
    assert await answered(run) == UNITS
    # The line comes with the receipt of the earlier run, which ends nothing of the later one.
    await until(lambda: any(line.startswith('"lookup" answered in ') for line in desk.lines()))
    before = len(beats(desk))
    await until(lambda: len(beats(desk)) > before)
    assert [(one.tool_call_id, one.run) for one in beats(desk)[-1].runs] == [(run.tool_call_id, 2)]
    later.ends.set()
    assert await answered(again) == UNITS


@pytest.mark.parametrize(
    ("reason", "why"),
    [("answered", "another run gave its answer first"), ("moved", "another host has the call")],
)
async def test_a_second_run_says_so_and_nothing_of_one_that_is_stopped_leaves(
    desk: Desk, reason: str, why: str
) -> None:
    one = Held()
    await serve(desk, one.run)
    run = await desk.offer(number=2)
    await until(lambda: one.starts == 1)
    run.say("stop", reason=reason)
    await until(lambda: len(desk.lines()) == 3)
    _, again, end = desk.lines()
    assert again == f'"lookup" starts again, run 2. {whose(run)}'
    assert re.fullmatch(rf'"lookup" ended after \d+\.\d s, for nothing: {why}\. {re.escape(whose(run))}', end)
    # The cancellation ended the function, and the error of it is no answer.
    assert (one.cancelled, run.results) == (1, [])


@pytest.mark.parametrize("reason", ToolRunEndReason)
async def test_the_log_tells_each_reason_of_an_end_in_words_of_its_own(desk: Desk, reason: ToolRunEndReason) -> None:
    one = Held()
    await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    run.say("stop", reason=reason)
    await until(lambda: len(desk.lines()) == 2)
    # The words for a reason that only a later version of Duale AI has.
    assert "Duale AI no longer waits for it" not in desk.lines()[1]


def full() -> None:
    raise TryAnotherHost("The disk is full.")


def forgiving() -> None:
    """Goes on after any error."""
    with suppress(Exception):
        full()


async def several_at_once() -> None:
    async def one() -> None:
        full()

    async with asyncio.TaskGroup() as group:
        group.create_task(one())


@pytest.mark.parametrize("function", [forgiving, several_at_once])
async def test_try_another_host_gives_the_call_back_and_the_model_reads_nothing_of_it(
    desk: Desk, function: Callable[[], object]
) -> None:
    await serve(desk, function)
    run = await desk.offer()
    assert await answered(run) == release(may_have_acted=False)
    await until(desk.problems)
    [told] = desk.problems()
    assert told.levelname == "WARNING"
    assert told.getMessage() == f'"lookup" released the call: The disk is full. {whose(run)}'
    assert told.exc_info is None


async def test_the_log_has_the_cause_of_try_another_host_and_the_model_does_not(desk: Desk) -> None:
    cause = ConnectionRefusedError("refused by 192.0.2.1")

    def connect() -> None:
        raise cause

    def lookup() -> None:
        try:
            connect()
        except ConnectionRefusedError as error:
            raise TryAnotherHost("No connection left.") from error

    await serve(desk, lookup)
    run = await desk.offer()
    assert await answered(run) == release(may_have_acted=False)
    await until(desk.problems)
    [told] = desk.problems()
    assert told.getMessage() == f'"lookup" released the call: No connection left. {whose(run)}'
    assert told.exc_info
    assert told.exc_info[1] is cause
    assert [frame.name for frame in traceback.extract_tb(told.exc_info[2])] == ["lookup", "connect"]


# What breaks


def refusing(platform: Platform, answer: OuterAnswer) -> list[OuterRequest]:
    """Answer in the place of Duale AI. Gives the tries that failed so: each one ends when it asks for the key."""
    tries: list[OuterRequest] = []

    def take(one: OuterRequest) -> OuterAnswer:
        if one.path != BRIDGE:
            return None
        if not one.is_websocket:
            tries.append(one)
        return answer

    platform.intercept(take)
    return tries


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (OuterReply(503), r"Duale AI could not answer \(HTTP 503\)\."),
        (OuterReply(502), r"Duale AI could not answer \(HTTP 502\)\."),
        # A general limit for one address: its body is in no form of Duale AI.
        (
            OuterReply(429, b'{"error": "rate_limited"}'),
            r"Duale AI received too many requests at once from this address\.",
        ),
        # Something on the way, such as the page of a hotel network.
        (
            OuterReply(200, b"<html>", {"Content-Type": "text/html"}),
            r"The answer did not come from Duale AI\. .+",
        ),
        (OuterReply(403, b"<html>"), r"The request was refused before Duale AI could read it \(HTTP 403\)\. .+"),
        (CUT, r"Duale AI cannot be reached at https://localhost:\d+: .+"),
    ],
)
async def test_serve_tools_goes_on_through_whatever_stands_in_the_way_says_it_once_and_says_when_it_is_over(
    desk: Desk, answer: OuterAnswer, says: str
) -> None:
    served = await serve(desk)
    await until(lambda: len(desk.lines()) == 1)
    tries = refusing(desk.platform, answer)
    desk.tool_calls.cut()
    await until(lambda: len(tries) > 6 and len(desk.lines()) > 1)
    desk.platform.intercept(lambda _: None)
    await until(lambda: len(desk.lines()) == 3)
    _, told, over = desk.lines()
    assert re.fullmatch(says + r" Trying again\.", told)
    assert re.fullmatch(r"Duale AI answers again, after \d+ s\.", over)
    assert [one.levelname for one in desk.problems()] == ["WARNING"]
    assert await answered(await desk.offer()) == UNITS
    assert not served.done()


async def test_a_host_that_finds_no_room_waits_in_silence_or_says_it_once_and_opens_later(desk: Desk) -> None:
    full = problem(503, "SERVICE_UNAVAILABLE", "No room is left", retryable=True)
    desk.platform.on("http-bridge", "GET", HOSTS, lambda _: Reply(503, full))
    declare(desk.sdk, units)
    served = asyncio.create_task(desk.sdk.serve_tools())
    await until(lambda: len(desk.platform.openings) > 3)
    assert desk.lines() == ["Duale AI could not answer. No room is left. (SERVICE_UNAVAILABLE) Trying again."]
    # Duale AI answered: no ordinary request asks why.
    assert desk.platform.outer_count("GET", BRIDGE) == 1
    desk.platform.on("http-bridge", "GET", HOSTS, lambda _: Reply(101))
    assert await answered(await desk.offer()) == UNITS
    assert not served.done()


async def test_a_token_that_may_open_no_connection_ends_serve_tools_with_the_words_of_duale_ai(desk: Desk) -> None:
    refusal = problem(403, "AUTHORIZATION_FAILED", "The caller lacks permission for this request.")
    desk.platform.on("http-bridge", "GET", HOSTS, lambda _: Reply(403, refusal))
    declare(desk.sdk, units)
    error = await settled(desk.sdk.serve_tools())
    assert isinstance(error, DualeAIAuthError)
    assert "The caller lacks permission for this request." in str(error)
    assert (len(desk.platform.openings), desk.tool_calls.opened) == (1, 0)


async def test_a_connection_that_is_cut_before_its_first_answer_is_a_failure_as_any_other(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    soon = timedelta(milliseconds=1)
    timing = replace(CLOSING, host=replace(QUICK_HOST, tries=(soon, soon, timedelta(seconds=1))))
    async with a_desk(platform, caplog, timing) as desk:
        served = await serve(desk)
        desk.tool_calls.cuts_hello = True
        desk.tool_calls.cut()
        await until(lambda: len(desk.lines()) == 2)
        opened = desk.tool_calls.opened
        assert desk.lines()[1] == (
            f"Duale AI cannot be reached at {platform.endpoint}: the connection was cut before an answer. Check this "
            "address, the network, and any proxy or firewall on the way. Trying again."
        )
        desk.tool_calls.cuts_hello = False
        await until(lambda: len(desk.lines()) == 3)
        assert re.fullmatch(r"Duale AI answers again, after \d+ s\.", desk.lines()[-1])
        # The waits grow: this was the next try.
        assert desk.tool_calls.opened == opened + 1
        assert not served.done()


async def test_functions_whose_connections_are_all_cut_end_with_the_reason(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(accept=timedelta(seconds=1))) as desk:
        desk.tool_calls.cuts_hello = True
        declare(desk.sdk, units)
        error = await settled(desk.sdk.serve_tools())
        assert isinstance(error, DualeAIConnectionError)
        assert f"at {platform.endpoint}: the connection was cut before an answer. Check" in str(error)


async def test_a_refusal_of_websockets_alone_is_told_once_it_is_sure(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    openings = 0

    async def way(one: OuterRequest) -> OuterAnswer:
        nonlocal openings
        if not one.is_websocket:
            return None
        openings += 1
        if openings > 2:
            await asyncio.Event().wait()
        return OuterReply(403)

    # For the WebSocket alone, from the third try on. The ordinary request that tells why has its own limit.
    async with a_desk(platform, caplog, hosting(open_late=timedelta(milliseconds=500))) as desk:
        platform.intercept(way)
        declare(desk.sdk, units)
        served = asyncio.create_task(desk.sdk.serve_tools())
        await until(lambda: openings > 3 and desk.lines())
        assert desk.lines() == [
            f"SDK Tools need a WebSocket connection to {platform.endpoint}, and something on the way refuses it or "
            "never answers. Ordinary requests pass. Ask whoever runs the proxy or the firewall to let WebSocket "
            "connections pass to this address, or to leave it out of TLS inspection. Trying again."
        ]
        platform.intercept(lambda _: None)
        assert await answered(await desk.offer()) == UNITS
        assert not served.done()


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        # Something on the way that knows nothing of the encryption, or that closes or keeps silent.
        (OuterSocket(speaks_the_encryption=False), "SDK Tools need a WebSocket connection to {endpoint}, "),
        (OuterSocket(), "SDK Tools need a WebSocket connection to {endpoint}, "),
        (OuterSocket(code=None), "SDK Tools need a WebSocket connection to {endpoint}, "),
        # The encryption says so with a code of its own.
        (OuterSocket(code=1011), "Duale AI could not answer (HTTP 503)."),
        (OuterSocket(code=4408), "Duale AI could not answer (HTTP 408)."),
    ],
)
async def test_a_websocket_that_ends_before_an_answer_says_what_the_developer_can_do(
    platform: Platform, caplog: pytest.LogCaptureFixture, answer: OuterSocket, says: str
) -> None:
    second = timedelta(seconds=1)
    # A silent one can also hold the try after the line.
    async with a_desk(platform, caplog, hosting(open=second, open_late=second)) as desk:
        platform.intercept(lambda one: answer if one.is_websocket else None)
        declare(desk.sdk, units)
        served = asyncio.create_task(desk.sdk.serve_tools())
        await until(desk.lines)
        [told] = desk.lines()
        assert told.startswith(says.format(endpoint=platform.endpoint))
        assert told.endswith(" Trying again.")
        platform.intercept(lambda _: None)
        assert await answered(await desk.offer()) == UNITS
        assert not served.done()


@pytest.mark.parametrize(("method", "path"), [("GET", BRIDGE), ("POST", EXCHANGE)])
async def test_a_key_or_a_credential_that_never_comes_does_not_hold_the_later_tries(
    platform: Platform, caplog: pytest.LogCaptureFixture, method: str, path: str
) -> None:
    async def never(one: OuterRequest) -> None:
        if one.path == path and not one.is_websocket:
            await asyncio.Event().wait()

    async with a_desk(platform, caplog, hosting(open=_SOON)) as desk:
        platform.intercept(never)
        declare(desk.sdk, units)
        served = asyncio.create_task(desk.sdk.serve_tools())
        await until(desk.lines)
        assert desk.lines() == [
            f"Duale AI cannot be reached at {platform.endpoint}: no answer in 0.1 s. Check this address, the network, "
            "and any proxy or firewall on the way. Trying again."
        ]
        # The next tries ask again.
        await until(lambda: platform.outer_count(method, path) > 2)
        platform.intercept(lambda _: None)
        assert await answered(await desk.offer()) == UNITS
        assert not served.done()


@pytest.mark.parametrize(
    ("later", "says"),
    [
        # Its credential has ended by then: the next try fails before the WebSocket.
        (CUT, "Duale AI cannot be reached at "),
        (OuterSocket(code=1011), "Duale AI could not answer (HTTP 503)."),
    ],
)
async def test_an_outage_is_told_wherever_the_tries_after_a_refused_websocket_fail(
    platform: Platform, caplog: pytest.LogCaptureFixture, later: OuterAnswer, says: str
) -> None:
    platform.lifetime = timedelta(milliseconds=500)
    timing = replace(CLOSING, host=replace(QUICK_HOST, tries=(timedelta(milliseconds=600),)))
    is_refused = has_passed = False

    def way(one: OuterRequest) -> OuterAnswer:
        nonlocal is_refused, has_passed
        is_websocket = one.is_websocket
        if not is_refused:
            is_refused = is_websocket
            return OuterReply(403) if is_websocket else None
        if not has_passed:
            # An ordinary request, just after.
            has_passed = one.path == BRIDGE
            return None
        return later if is_websocket or later is CUT else None

    async with a_desk(platform, caplog, timing) as desk:
        platform.intercept(way)
        declare(desk.sdk, units)
        served = asyncio.create_task(desk.sdk.serve_tools())

        def outages() -> list[str]:
            # On a slow computer, a renewal of the credential can fail too, just before its end.
            return [line for line in desk.lines() if not line.startswith("The access to Duale AI ends in ")]

        await until(outages)
        [told] = outages()
        assert told.startswith(says)
        assert told.endswith(" Trying again.")
        assert not served.done()


async def test_the_host_waits_when_duale_ai_asks_for_it_and_never_longer_than_its_own_longest_wait(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    waits = {"tries": (timedelta(0), timedelta(milliseconds=500)), "spread": timedelta(0)}
    async with a_desk(platform, caplog, replace(CLOSING, host=replace(QUICK_HOST, **waits))) as desk:
        await serve(desk)
        busy = problem(503, "SERVICE_UNAVAILABLE", "Busy.", retryable=True, retry_after_seconds=60)
        began = time.monotonic()
        desk.tool_calls.refuse(busy)
        await until(lambda: desk.tool_calls.opened == 2)
        # Never longer than the longest wait of its own: the calls that it runs would go to another host.
        assert time.monotonic() - began >= 0.5


@pytest.mark.parametrize("loss", ["a cut", "an outage"])
async def test_the_hosts_that_lost_duale_ai_together_do_not_come_back_together(
    platform: Platform, caplog: pytest.LogCaptureFixture, loss: str
) -> None:
    hosts, second = 12, timedelta(seconds=1)
    waits = {"back_idle": (timedelta(0), second)} if loss == "a cut" else {"tries": (timedelta(0),), "spread": second}
    async with a_desk(platform, caplog, replace(CLOSING, host=replace(QUICK_HOST, **waits))) as desk:
        for number in range(hosts):
            await serve(desk, sdk=desk.another(token=platform.token_of(f"desk-{number}")))
        if loss == "an outage":
            tries = refusing(platform, OuterReply(503))
        desk.tool_calls.cut()
        if loss == "an outage":
            # Until the third one of each host, they come at once.
            await until(lambda: len(tries) >= 3 * hosts)
            platform.intercept(lambda _: None)
        await until(lambda: desk.tool_calls.opened > hosts)
        first = time.monotonic()
        await until(lambda: desk.tool_calls.opened == 2 * hosts)
        # Twelve moments, each anywhere in one second, all but never stay in a third of it.
        assert time.monotonic() - first > 0.3


async def test_an_outage_that_nobody_waits_for_any_more_is_over_and_the_next_one_has_its_own_line(desk: Desk) -> None:
    refusing(desk.platform, OuterReply(503))
    declare(desk.sdk, units)

    def tries() -> int:
        # The one of a host that never worked ends at its first question, for the key.
        return desk.platform.outer_count("GET", BRIDGE)

    async def ask_in_vain() -> None:
        before = tries()
        asked = asyncio.create_task(settled(desk.sdk.ask("Work.")))
        await until(lambda: tries() > before + 1)
        asked.cancel()
        # Longer than the longest wait between two tries. Sooner, the next one can still find the outage of this one.
        await asyncio.sleep(0.2)

    async with asyncio.timeout(10):
        while len(desk.lines()) < 2:
            await ask_in_vain()
    assert desk.lines() == ["Duale AI could not answer (HTTP 503). Trying again."] * 2


async def test_an_opening_or_two_that_fail_while_all_is_well_are_tried_again_in_silence(desk: Desk) -> None:
    refusals = 1

    def way(one: OuterRequest) -> OuterAnswer:
        nonlocal refusals
        if not one.is_websocket or refusals == 0:
            return None
        refusals -= 1
        return OuterReply(503)

    desk.platform.intercept(way)
    await serve(desk)
    # For whoever looks for the cause.
    await until(lambda: "The WebSocket did not open: HTTP 503." in desk.lines(logging.DEBUG))
    refusals = 2
    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 2 and desk.tool_calls.registered == 1)
    await desk.close()
    [told] = desk.lines()
    assert told.startswith("Serving 1 Tool of Agent stock-desk from ")
    assert refusals == 0


@pytest.mark.parametrize("forget", [Platform.rotate_key, Platform.revoke])
async def test_a_key_or_a_credential_that_duale_ai_no_longer_knows_is_replaced_in_silence(
    desk: Desk, forget: Callable[[Platform], None]
) -> None:
    await serve(desk)
    await until(desk.lines)
    forget(desk.platform)
    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 2 and desk.tool_calls.registered == 1)
    await desk.close()
    assert len(desk.lines()) == 1


async def test_a_token_that_no_longer_works_ends_serve_tools_with_an_error_that_shows_only_its_end(desk: Desk) -> None:
    served = await serve(desk)
    desk.tool_calls.refuse(problem(401, "AUTHENTICATION_FAILED", "Service token is not valid"))
    wrong = desk.another(token=f"dualeai_wrong-{desk.platform.token[-4:]}")
    declare(wrong, units)
    for error in (await settled(served), await settled(wrong.serve_tools())):
        assert isinstance(error, DualeAIAuthError)
        assert str(error) == (
            f"Duale AI at {desk.platform.endpoint} refuses the token that ends in {desk.platform.token[-4:]}: it was "
            "cut, has ended, was revoked, or belongs to a deleted account or another environment."
        )


async def test_a_key_that_no_trusted_root_signed_ends_serve_tools_with_an_error_that_names_no_file(
    desk: Desk, tmp_path: Path
) -> None:
    # Another SDK of the process, with the same token, trusts the key: its connection is not for this one.
    served = await serve(desk)
    root = generate_root_key_pair().public_key
    other = desk.another(trusted_roots_file=roots_file(tmp_path, root))
    declare(other, units)
    error = await settled(other.serve_tools())
    assert isinstance(error, ConfigurationError)
    # Each client of a host can have the same roots in a file of its own.
    assert str(error) == (
        f"The key of the service at {desk.platform.endpoint} is signed by none of the roots that the SDK trusts "
        f"({fingerprint_of(root)}). Ask the administrator of the installation at this address for the file of its root "
        "public keys. If that is done, something on the way, such as a proxy, changes the key or gives an old one: "
        "check it. If it replaced the key, it could read the service token too: replace the token."
    )
    assert (desk.tool_calls.opened, desk.tool_calls.registered) == (1, 1)
    assert await answered(await desk.offer()) == UNITS
    assert not served.done()


async def test_sdks_that_trust_the_same_roots_are_one_host_wherever_each_one_reads_them(
    desk: Desk, tmp_path: Path
) -> None:
    # The first one reads the file that the environment names.
    await serve(desk)
    other = desk.another(agent_id="invoice-desk", trusted_roots_file=roots_file(tmp_path, ROOT.public_key))
    await serve(desk, sdk=other)
    assert (desk.tool_calls.opened, desk.tool_calls.registered) == (1, 2)


async def test_a_host_that_runs_ends_once_no_trusted_root_signed_the_new_key(desk: Desk) -> None:
    served = await serve(desk)
    desk.tool_calls.lost["receipt"] = 1
    run = await desk.offer()
    assert await answered(run) == UNITS
    desk.platform.rotate_key(generate_root_key_pair())
    desk.tool_calls.cut()
    error = await settled(served)
    assert isinstance(error, ConfigurationError)
    assert "is signed by none of the roots that the SDK trusts" in str(error)
    assert desk.tool_calls.opened == 1
    # The answer left, and nobody here can know whether it counted.
    says = "and Duale AI did not say whether its answer counted."
    assert re.fullmatch(rf'"lookup" ended after \d+\.\d s, {says} {re.escape(whose(run))}', desk.lines()[-1])


async def test_an_answer_that_never_left_a_refused_host_is_told_as_work_for_nothing(desk: Desk) -> None:
    one = Held()
    served = await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    away = refusing(desk.platform, CUT)
    desk.tool_calls.cut()
    await until(lambda: away)
    one.ends.set()
    before = len(away)
    # By then, the host has heard the answer.
    await until(lambda: len(away) > before + 1)
    desk.platform.rotate_key(generate_root_key_pair())
    desk.platform.intercept(lambda _: None)
    assert isinstance(await settled(served), ConfigurationError)
    assert desk.lines()[-1].endswith(f" s, for nothing: this host may no longer serve it. {whose(run)}")


async def test_a_problem_of_the_whole_connection_ends_what_duale_ai_never_took_and_spares_the_rest(desk: Desk) -> None:
    await serve(desk)
    desk.tool_calls.lost["registered"] = 1
    other = desk.another(agent_id="invoice-desk")
    declare(other, units)
    refused = asyncio.create_task(settled(other.serve_tools()))
    await until(lambda: desk.tool_calls.registered == 2)
    desk.tool_calls.refuse(problem(422, "VALIDATION_ERROR", "A message of the Tool Host is not valid."))
    error = await refused
    assert isinstance(error, BusinessError)
    assert error.code == "VALIDATION_ERROR"
    await until(lambda: desk.tool_calls.registered == 1)
    assert await answered(await desk.offer()) == UNITS


@pytest.mark.parametrize("asks", ["serve_tools", "ask"])
@pytest.mark.parametrize(("ahead", "says"), [(60, r"(59|6\d) s ahead"), (-400, r"(39\d|400) s behind")])
async def test_a_wrong_clock_is_the_error_that_the_caller_gets(desk: Desk, asks: str, ahead: int, says: str) -> None:
    desk.platform.clock_skew(timedelta(seconds=ahead))
    desk.platform.on("http-bridge", "GET", HOSTS, lambda _: WRONG_DATE)
    declare(desk.sdk, units)
    error = await settled(desk.sdk.serve_tools() if asks == "serve_tools" else desk.sdk.ask("Work."))
    assert isinstance(error, DualeAIConnectionError)
    assert re.fullmatch(
        rf"The clock of this machine is wrong, {says}: Duale AI refuses its encrypted requests\. Set it, "
        r"then try again\.",
        str(error),
    )


async def test_functions_that_duale_ai_does_not_take_in_time_are_an_error_and_no_task_starts(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(accept=_SOON, linger=LONG)) as desk:
        desk.tool_calls.is_silent = True
        declare(desk.sdk, units)
        error = await settled(desk.sdk.ask("Work.", task_id=TASK))
        assert isinstance(error, DualeAIConnectionError)
        assert (error.retryable, error.task_id) == (True, TASK)
        assert str(error) == (
            f"Duale AI cannot be reached at {platform.endpoint}: no answer in 0.1 s. Check this address, the network, "
            "and any proxy or firewall on the way."
        )
        assert platform.received == []
        # The next ones do not wait on a connection that gives no answer.
        await until(lambda: not desk.tool_calls.links)


async def test_ask_gives_up_on_its_functions_when_its_caller_does(desk: Desk) -> None:
    desk.tool_calls.is_silent = True
    declare(desk.sdk, units)
    impatient = asyncio.create_task(desk.sdk.ask("Work.", task_id=TASK))
    await until(lambda: desk.tool_calls.opened == 1)
    impatient.cancel()
    with pytest.raises(asyncio.CancelledError):
        await impatient
    await until(lambda: not desk.tool_calls.links)


async def test_a_caller_that_gives_up_does_not_end_the_functions_of_another_one(desk: Desk) -> None:
    desk.tool_calls.lost["registered"] = 1
    declare(desk.sdk, units)
    impatient, patient = (asyncio.create_task(desk.sdk.ask("Work.", task_id=TASK)) for _ in range(2))
    await until(lambda: desk.tool_calls.registered == 1)
    impatient.cancel()
    with pytest.raises(asyncio.CancelledError):
        await impatient
    desk.tool_calls.cut()
    await patient
    assert await answered(await desk.offer()) == UNITS


# Later versions


async def test_a_message_a_field_and_a_reason_that_this_version_does_not_know_change_nothing(desk: Desk) -> None:
    one = Held()
    await serve(desk, one.run)
    await until(desk.lines)
    [link] = desk.tool_calls.links
    link.write({"type": "weather", "sky": "blue"})
    link.write({"type": "heartbeat", "number": 1, "open_circuits": [], "sky": "blue"})
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    link.write({"type": "stop", "tool_call_id": run.tool_call_id, "run": 1, "reason": "weather"})
    await until(lambda: one.cancelled == 1 and len(desk.lines()) == 2)
    assert desk.lines()[1].endswith(f" s, for nothing: Duale AI no longer waits for it. {whose(run)}")
    assert desk.tool_calls.opened == 1


async def test_a_message_that_cannot_be_read_is_told_without_what_it_holds_and_costs_nothing_else(desk: Desk) -> None:
    await serve(desk)
    desk.tool_calls.links[0].write({"type": "offer", "input": {"code": "secret-7654321"}})
    await until(desk.problems)
    [told] = desk.problems()
    assert told.levelname == "ERROR"
    assert "offer" in told.getMessage()
    assert "secret-7654321" not in desk.log.text
    assert await answered(await desk.offer()) == UNITS
    assert desk.tool_calls.opened == 1


# The log


async def test_the_log_says_what_a_host_serves_and_never_what_a_call_holds(desk: Desk) -> None:
    def lookup(sku: str) -> dict[str, str]:
        if sku.startswith("fail"):
            raise ValueError("The stock is closed")
        return {"sku": sku, "note": "secret-7654321"}

    desk.sdk.tool(name="refund", description="Refund.", timeout=timedelta(seconds=1.5))(units)
    await serve(desk, lookup)
    given: list[JsonValue] = ["ok-secret-7654321", "fail-secret-7654321", {"secret-7654321": "secret-7654321"}]
    runs = [await desk.offer({"sku": sku}) for sku in given]
    await until(lambda: len(desk.lines()) == 4)
    serving, *lines = desk.lines()
    assert re.fullmatch(
        r"Serving 2 Tools of Agent stock-desk from .+ \(\d+\): refund \(1\.5 s\), lookup \(60 s\)\. Up to 100 calls at "
        r"once\.",
        serving,
    )
    assert sorted(re.sub(r"\d+\.\d s", "0.0 s", line) for line in lines) == sorted(
        [
            f'"lookup" answered in 0.0 s. {whose(runs[0])}',
            f'"lookup" failed after 0.0 s: ValueError: The stock is closed. {whose(runs[1])}',
            f'"lookup" did not run: wrong input "sku". {whose(runs[2])}',
        ]
    )
    assert "secret-7654321" not in desk.log.text
    assert desk.platform.token not in desk.log.text
    # For a format with the file and the line: not one place for all that the SDK says.
    assert len({(one.pathname, one.lineno) for one in desk.log.records}) > 1


async def test_a_function_that_duale_ai_stops_calling_on_this_host_is_told_once(desk: Desk) -> None:
    await serve(desk)
    await until(desk.lines)

    async def after(more: int) -> None:
        before = len(beats(desk))
        await until(lambda: len(beats(desk)) > before + more)

    circuit: dict[str, object] = {"agent_id": "stock-desk", "tool_name": "lookup", "remaining_ms": 4_500}
    desk.tool_calls.open_circuits = [circuit]
    await after(3)
    desk.tool_calls.open_circuits = []
    await after(2)
    desk.tool_calls.open_circuits = [circuit]
    await after(3)
    await desk.close()
    told = '"lookup" gets no call for 5 s on this host: several runs in a row gave no result.'
    assert desk.lines()[1:] == [told, told]


# serve_tools()


async def test_a_signal_ends_serve_tools_without_an_error_and_the_calls_that_wait(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(stop=timedelta(milliseconds=500))) as desk:
        before = [signal.getsignal(one) for one in (signal.SIGTERM, signal.SIGINT)]
        short, long, served = await two_calls(desk)
        waiting = asyncio.create_task(settled((await desk.sdk.ask("Work.", task_id=OTHER_TASK)).result()))
        await until(lambda: desk.tasks[OTHER_TASK].readers == 1)
        ended, given = await desk.offer({"which": "short"}), await desk.offer({"which": "long"})
        await until(lambda: short.starts + long.starts == 2)

        signal.raise_signal(signal.SIGTERM)
        await until(lambda: desk.tool_calls.said(ToolHostSlots)[-1].stopping)
        # As many as came: it can start no other.
        assert desk.tool_calls.said(ToolHostSlots)[-1].offers_allowed == 2
        # No new function while the process stops: nobody would answer its calls.
        late = desk.another(agent_id="invoice-desk")
        declare(late, units)
        assert isinstance(await settled(late.ask("Work.")), DualeAIConnectionError)
        short.ends.set()
        await served
        error = await waiting
        assert isinstance(error, DualeAIConnectionError)
        assert str(error) == "The SDK was closed before this call ended. close() stops no Task."
        assert ended.results == [UNITS]
        assert (given.results, long.cancelled) == ([release(may_have_acted=True)], 1)
        assert "Stopping: 2 calls still run, 0.5 s at most." in desk.lines()
        released = f'"lookup" released the call: this host stops. {whose(given)}'
        assert desk.lines()[-2:] == [released, "Stopped."]
        assert [signal.getsignal(one) for one in (signal.SIGTERM, signal.SIGINT)] == before
        # The SDK works after it: only `close()` ends it.
        await desk.sdk.ask("Work.", task_id=TASK)


async def test_whoever_gives_serve_tools_up_takes_its_functions_back(desk: Desk) -> None:
    # As a web server does when it ends.
    one = Held()
    served = await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    served.cancel()
    assert isinstance(await settled(served), asyncio.CancelledError)
    assert (run.results, one.cancelled) == ([release(may_have_acted=True)], 1)
    await until(lambda: not desk.tool_calls.links)


async def test_a_host_that_stops_takes_neither_an_offer_nor_a_task_of_its_own_sdk(desk: Desk) -> None:
    one = Held()
    served = await serve(desk, one.run)
    run = await desk.offer()
    await until(lambda: one.starts == 1)
    signal.raise_signal(signal.SIGTERM)
    await until(lambda: desk.tool_calls.said(ToolHostSlots)[-1].stopping)
    # It left before Duale AI heard of the stop.
    crosses = await desk.offer()
    assert await answered(crosses) == release(may_have_acted=False)
    error = await settled(desk.sdk.ask("Work.", task_id=OTHER_TASK))
    assert isinstance(error, DualeAIConnectionError)
    assert (str(error), error.task_id) == (
        "The SDK was closed before this call ended. close() stops no Task.",
        OTHER_TASK,
    )
    # Its functions would leave before their first call.
    assert desk.tasks == {}
    one.ends.set()
    await served
    assert (run.results, one.starts) == ([UNITS], 1)


async def test_a_signal_ends_a_call_that_waits_between_two_tries(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, replace(CLOSING, first_wait=LONG, last_wait=LONG)) as desk:
        platform.on("http-bridge", "GET", f"{TASKS}/{TASK}", lambda _: Reply(503))
        waiting = asyncio.create_task(settled(desk.sdk.open_task(TASK).result()))
        await until(lambda: platform.received)
        served = await serve(desk)
        signal.raise_signal(signal.SIGINT)
        await served
        error = await waiting
        assert isinstance(error, DualeAIConnectionError)
        assert (str(error), error.task_id) == (
            "The SDK was closed before this call ended. close() stops no Task.",
            TASK,
        )


async def test_whoever_listened_to_a_signal_before_hears_it_too_and_gets_it_back_from_the_last_of_two(
    desk: Desk,
) -> None:
    heard: list[int] = []

    def of_a_web_server(number: int, _: object) -> None:
        heard.append(number)

    before = signal.signal(signal.SIGTERM, of_a_web_server)
    try:
        first, other = await serve(desk), desk.another(agent_id="invoice-desk")
        second = await serve(desk, sdk=other)
        await desk.sdk.close()
        await first
        assert signal.getsignal(signal.SIGTERM) != of_a_web_server
        signal.raise_signal(signal.SIGTERM)
        await second
        assert signal.getsignal(signal.SIGTERM) == of_a_web_server
    finally:
        signal.signal(signal.SIGTERM, before)
    # It has its own work to do at a signal.
    assert heard == [signal.SIGTERM]


async def test_a_platform_that_says_nothing_any_more_does_not_keep_the_process(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog, hosting(stop=_SOON, receipts=_SOON)) as desk:
        one = Held()
        served = await serve(desk, one.run)
        run = await desk.offer()
        await until(lambda: one.starts == 1)
        desk.tool_calls.is_silent = True
        signal.raise_signal(signal.SIGTERM)
        one.ends.set()
        await served
        *_, told, last = desk.lines()
        says = "and Duale AI did not say whether its answer counted."
        assert re.fullmatch(rf'"lookup" ended after \d+\.\d s, {says} {re.escape(whose(run))}', told)
        assert last == "Stopped."


async def test_a_signal_before_duale_ai_took_the_functions_ends_serve_tools_at_once(desk: Desk) -> None:
    desk.tool_calls.is_silent = True
    declare(desk.sdk, units)
    served = asyncio.create_task(desk.sdk.serve_tools())
    await until(lambda: desk.tool_calls.opened == 1)
    signal.raise_signal(signal.SIGINT)
    await served
    assert desk.lines() == ["Stopping: no call runs.", "Stopped."]


async def test_serve_tools_refuses_what_cannot_work_and_says_what_to_do(desk: Desk) -> None:
    with pytest.raises(ConfigurationError, match=r"^serve_tools\(\) has no function to serve: put @sdk\.tool\(\) on"):
        await desk.sdk.serve_tools()
    served = await serve(desk)
    with pytest.raises(ConfigurationError, match=r"^serve_tools\(\) runs already: one call serves every function\.$"):
        await desk.sdk.serve_tools()
    with pytest.raises(TypeError, match=r'^"refund" is declared after serve_tools\(\): declare every function before'):
        declare(desk.sdk, units, name="refund")
    await desk.sdk.close()
    await served
    for call in (desk.sdk.serve_tools(), desk.sdk.ask("Work.")):
        assert "The SDK was closed" in str(await settled(call))


@pytest.mark.parametrize("fault", [a_log_that_raises, a_record_that_raises])
async def test_a_log_that_raises_never_ends_the_host_and_its_fault_shows(
    platform: Platform,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    fault: Callable[[], AbstractContextManager[None]],
) -> None:
    async with a_desk(platform, caplog) as desk:
        served = await serve(desk)
        with fault():
            tries = refusing(platform, OuterReply(503))
            desk.tool_calls.cut()
            # The outage is told by then.
            await until(lambda: len(tries) > 4)
            platform.intercept(lambda _: None)
            assert await answered(await desk.offer()) == UNITS
            signal.raise_signal(signal.SIGTERM)
            await served
            await desk.sdk.close()
        assert "LookupError: No request here" in capsys.readouterr().err


async def test_a_log_that_raises_costs_no_function_its_result(
    platform: Platform, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # As a process that runs in the background can do.
    monkeypatch.setattr("sys.stderr", io.StringIO())
    sys.stderr.close()
    async with a_desk(platform, caplog, replace(CLOSING, held=timedelta(milliseconds=20))) as desk:

        async def lookup() -> str:
            time.sleep(0.1)  # noqa: ASYNC251 -- the fault that the SDK warns of
            return units()

        await serve(desk, lookup)
        with a_log_that_raises():
            assert await answered(await desk.offer()) == UNITS


class Slow(logging.Handler):
    """A handler that takes its time, as one that sends a mail does."""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.texts: list[str] = []
        self.goes = threading.Event()
        """Set, it no longer waits."""
        self._seconds = seconds

    def emit(self, record: logging.LogRecord) -> None:
        self.goes.wait(self._seconds)
        self.texts.append(record.getMessage().partition(" (")[0])


@contextmanager
def a_slow_log(seconds: float) -> Generator[Slow]:
    slow, log = Slow(seconds), logging.getLogger("dualeai")
    log.addHandler(slow)
    try:
        yield slow
    finally:
        slow.goes.set()
        log.removeHandler(slow)


async def test_a_log_that_never_answers_holds_neither_a_call_nor_the_end_of_the_host(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    async with a_desk(platform, caplog) as desk:
        short, long, served = await two_calls(desk)
        with a_slow_log(LONG.total_seconds()) as log:
            ended, still = await desk.offer({"which": "short"}), await desk.offer({"which": "long"})
            await until(lambda: short.starts + long.starts == 2)
            short.ends.set()
            assert await answered(ended) == UNITS
            before = len(beats(desk))
            await until(lambda: len(beats(desk)) > before + 3)
            long.ends.set()
            assert await answered(still) == UNITS
            signal.raise_signal(signal.SIGTERM)
            await until(served.done)
            assert log.texts == []
            log.goes.set()
            await until(lambda: len(log.texts) == 4)
            # The signal and the receipt of the last call come in any order.
            texts = [re.sub(r"\d+\.\d", "…", text) for text in log.texts]
            assert sorted(texts) == ['"lookup" answered in … s.'] * 2 + ["Stopped.", "Stopping: no call runs."]


async def test_the_lines_of_a_host_are_out_before_the_process_can_end(desk: Desk) -> None:
    def lookup() -> str:
        raise RuntimeError("no database")

    served = await serve(desk, lookup)
    with a_slow_log(0.05) as log:
        for _ in range(3):
            await answered(await desk.offer())
        signal.raise_signal(signal.SIGTERM)
        await served
        failed = '"lookup" failed after … s: RuntimeError: no database.'
        assert [re.sub(r"\d+\.\d", "…", text) for text in log.texts] == [
            *[failed] * 3,
            "Stopping: no call runs.",
            "Stopped.",
        ]


async def test_a_thread_that_ends_by_itself_is_told_and_the_next_functions_start_another(desk: Desk) -> None:
    # The host of another token goes on.
    await serve(desk, sdk=desk.another(token=desk.platform.token_of("florist")))
    before = threads()
    served = await serve(desk)
    # Those that open its connection end by themselves.
    await until(lambda: len(threads() - before) == 1)
    [host] = threads() - before
    assert host.ident
    # Only a fault of this package does it, or of the computer.
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(host.ident), ctypes.py_object(SystemExit))
    assert "The thread that hosts your functions ended by itself." in str(await settled(served))
    assert any(one.levelname == "ERROR" and one.exc_info for one in desk.problems())
    # Duale AI hears of it now, and not by a silence.
    await until(lambda: len(desk.tool_calls.links) == 1)
    await serve(desk, sdk=desk.another())
    assert await answered(await desk.offer()) == UNITS
    assert len(desk.tool_calls.links) == 2


async def test_a_thread_that_ends_at_its_start_is_told_and_the_next_functions_start_another(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    start, faults = aiohttp.TCPConnector.__init__, [OSError(errno.EMFILE, "Too many open files")]

    def start_or_fail(connector: aiohttp.TCPConnector, **options: object) -> None:
        # The client has its own connections, in the thread of the test.
        if threading.current_thread() is not threading.main_thread() and faults:
            raise faults.pop()
        start(connector, **options)  # ty: ignore[invalid-argument-type] -- passes on whatever it is given

    monkeypatch.setattr(aiohttp.TCPConnector, "__init__", start_or_fail)
    served = await serve(desk)
    assert "The thread that hosts your functions ended by itself." in str(await settled(served))
    await serve(desk, sdk=desk.another())
    assert await answered(await desk.offer()) == UNITS


async def test_a_host_comes_back_after_a_try_for_which_the_system_had_no_thread(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    served, start = await serve(desk), threading.Thread.start
    refused: list[str] = []

    def refuse_one(thread: threading.Thread) -> None:
        # Those of the platform are no daemon.
        if not refused and thread.daemon:
            refused.append(thread.name)
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse_one)
    desk.tool_calls.cut()
    await until(lambda: desk.tool_calls.opened == 2 or served.done())
    assert refused
    assert await answered(await desk.offer()) == UNITS
    assert not served.done()


async def test_a_thread_that_the_system_refuses_leaves_none_of_the_log_and_the_next_functions_start_one(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The system has one left: enough for the log, and none for the host. `close()` waited for the threads of the hosts
    # before this test, so none of them still holds the log, whose thread would then be there already.
    before, start, left = threads(), threading.Thread.start, 1

    def refuse(thread: threading.Thread) -> None:
        nonlocal left
        if thread.daemon:
            if left == 0:
                raise RuntimeError("can't start new thread")
            left -= 1
        start(thread)

    with monkeypatch.context() as system:
        system.setattr(threading.Thread, "start", refuse)
        assert "can't start new thread" in str(await settled(await serve(desk)))
    await until(lambda: threads() <= before)
    await serve(desk, sdk=desk.another())
    assert await answered(await desk.offer()) == UNITS
