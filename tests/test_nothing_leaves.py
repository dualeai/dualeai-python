"""What is printed, logged or sent to a crash reporter never holds a secret, nor the words of a Task.

Each run goes through a proxy with a password, at the level DEBUG, and ends in another way.
"""

import asyncio
import logging
import pickle
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta

import pytest
from pydantic import BaseModel, JsonValue

from dualeai import DualeAIError, DualeAISDK, FileData, ResultValidationError, ToolContext
from tests.support.libraries import SIGNATURE, Libraries
from tests.support.live_task import TASKS, LiveTask, settled, until
from tests.support.platform import CUT, EXCHANGE, OuterReply, Platform, Reply, problem
from tests.support.proxy import running_proxy
from tests.support.shared import QUICK, sdk_on

TASK = "order-1042"
PASSWORD = "pass-1137"

# The words of the Task and of its function
OBJECTIVE = "objective-2248"
INPUT = "input-3359"
RETURNED = "returned-4461"
ANSWER = "answer-5572"
CONTENT = "content-6683"
DESCRIPTION = "description-7794"
WORDS = (OBJECTIVE, INPUT, RETURNED, ANSWER, CONTENT, DESCRIPTION)


@dataclass
class World:
    """One client and what surrounds it."""

    sdk: DualeAISDK
    platform: Platform
    task: LiveTask
    log: pytest.LogCaptureFixture

    async def call(self, inputs: dict[str, JsonValue]) -> None:
        """Have the model call the declared function, once Duale AI has the Task."""
        await until(lambda: self.platform.bodies(TASKS))
        await self.platform.tool_calls.offer("lookup", inputs, task_id=TASK)

    async def ask(self, **options: object) -> object:
        """Delegate the Task and wait for its result."""
        asked = await self.sdk.ask(OBJECTIVE, task_id=TASK, **options)  # ty: ignore[no-matching-overload] -- any option
        return await asked.result()

    async def ask_with_a_file(self) -> object:
        return await self.ask(files=[FileData(CONTENT.encode(), "order.txt", DESCRIPTION)])


class StockError(Exception):
    """An error of the declared function."""


class Order(BaseModel):
    units: int


@pytest.fixture
async def world(
    platform: Platform, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[World]:
    caplog.set_level(logging.DEBUG)
    Libraries(platform)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    timing = replace(QUICK, attempts=2, document_poll=timedelta(milliseconds=5), close=timedelta(milliseconds=50))
    async with running_proxy() as proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://user:{PASSWORD}@{proxy.address}")
        async with sdk_on(platform, timing) as sdk:
            yield World(sdk, platform, LiveTask(platform, TASK), caplog)
        assert proxy.heads, "no request went through the proxy"


def outside(world: World, answer: OuterReply | None, *, method: str, path: str) -> None:
    """Answer in the place of Duale AI or of the storage. `None` cuts the connection."""
    world.platform.intercept(
        lambda one: (answer or CUT) if one.method == method and one.path.startswith(path) else None
    )


# How a run can end


async def well(world: World) -> object:
    """Call a function, then give a result."""

    @world.sdk.tool(description="Look.", timeout=timedelta(seconds=5))
    async def lookup(sku: str) -> str:
        assert sku == INPUT
        return RETURNED

    world.task.write(ANSWER)
    waiting = asyncio.create_task(world.ask_with_a_file())
    await world.call({"sku": INPUT})
    await until(lambda: '"lookup" answered in ' in world.log.text)
    world.task.complete(ANSWER)
    return await waiting


async def exchange_cut(world: World) -> object:
    outside(world, None, method="POST", path=EXCHANGE)
    return await world.ask()


async def exchange_refused(world: World) -> object:
    outside(world, OuterReply(401), method="POST", path=EXCHANGE)
    return await world.ask()


async def exchange_that_cannot_be_read(world: World) -> object:
    outside(world, OuterReply(201, b'{"psk_id": 5}'), method="POST", path=EXCHANGE)
    return await world.ask()


async def request_refused(world: World) -> object:
    refusal = Reply(422, problem(422, "VALIDATION_ERROR", "One value is refused."))
    world.platform.on("http-bridge", "POST", TASKS, lambda _: refusal)
    return await world.ask()


async def request_lost(world: World) -> object:
    world.platform.on("http-bridge", "POST", TASKS, lambda _: CUT)
    return await world.ask()


async def task_failed(world: World) -> object:
    failure = problem(503, "SERVICE_UNAVAILABLE", "No model could answer.")
    world.task.write(ANSWER).send({"type": "task.error", "data": failure})
    return await world.ask()


async def event_that_cannot_be_read(world: World) -> object:
    world.task.write(ANSWER).send({"type": "task.completed", "result": {"completion": {"text": ANSWER}}})
    return await world.ask()


async def result_of_another_type(world: World) -> object:
    world.task.complete(None, {"units": ANSWER, "note": ANSWER})
    return await world.ask(result=Order)


async def storage_cut(world: World) -> object:
    outside(world, None, method="PUT", path="/storage/")
    return await world.ask_with_a_file()


async def storage_refused(world: World) -> object:
    outside(world, OuterReply(403, f"<Error>{SIGNATURE}</Error>".encode()), method="PUT", path="/storage/")
    return await world.ask_with_a_file()


async def function_that_raises(world: World) -> object:
    @world.sdk.tool(description="Look.", timeout=timedelta(seconds=5))
    async def lookup(sku: str, ctx: ToolContext) -> str:
        raise StockError(f"{sku} is not in stock")

    waiting = asyncio.create_task(world.ask())
    await world.call({"sku": INPUT})
    await until(lambda: "StockError" in world.log.text)
    world.task.complete(ANSWER)
    return await waiting


async def function_whose_result_cannot_be_sent(world: World) -> object:
    @world.sdk.tool(description="Look.", timeout=timedelta(seconds=5))
    async def lookup(sku: str) -> dict[str, bytes]:
        return {"photo": RETURNED.encode() + b"\xff"}

    waiting = asyncio.create_task(world.ask())
    await world.call({"sku": INPUT})
    await until(lambda: "binary data" in world.log.text)
    world.task.complete(ANSWER)
    return await waiting


async def input_that_is_refused(world: World) -> object:
    @world.sdk.tool(description="Look.", timeout=timedelta(seconds=5))
    async def lookup(units: int) -> None: ...

    waiting = asyncio.create_task(world.ask())
    await world.call({"units": INPUT})
    await until(lambda: "wrong input" in world.log.text)
    world.task.complete(ANSWER)
    return await waiting


async def close_in_the_middle(world: World) -> object:
    runs = asyncio.Event()

    @world.sdk.tool(description="Look.", timeout=timedelta(seconds=5))
    async def lookup(sku: str) -> str:
        runs.set()
        await asyncio.Event().wait()
        return RETURNED

    world.task.write(ANSWER)
    waiting = asyncio.create_task(world.ask())
    await world.call({"sku": INPUT})
    await runs.wait()
    await until(lambda: world.task.readers == 1)
    await world.sdk.close()
    return await waiting


ENDS_WITH_A_RESULT = (
    well,
    function_that_raises,
    function_whose_result_cannot_be_sent,
    input_that_is_refused,
)
ENDS_WITH_AN_ERROR = (
    exchange_cut,
    exchange_refused,
    exchange_that_cannot_be_read,
    request_refused,
    request_lost,
    task_failed,
    event_that_cannot_be_read,
    result_of_another_type,
    storage_cut,
    storage_refused,
    close_in_the_middle,
)


def logged(log: pytest.LogCaptureFixture) -> str:
    """All that a log holds, the fields that no format prints included."""
    return "\n".join([log.text, *(repr(vars(record)) for record in log.records)])


def printed(error: BaseException | None) -> str:
    """What `print()` and a traceback show."""
    return "" if error is None else "\n".join([str(error), repr(error), *traceback.format_exception(error)])


def reported(error: BaseException | None) -> str:
    """What a crash reporter that keeps local variables sends, for each error behind this one too."""
    if error is None:
        return ""
    shown: list[str] = []
    for frame, _ in traceback.walk_tb(error.__traceback__):
        # The variables of this file hold what it looks for.
        if frame.f_code.co_filename != __file__:
            shown += [f"{name} = {value!r}" for name, value in frame.f_locals.items()]
    return "\n".join([printed(error), *shown, reported(error.__cause__), reported(error.__context__)])


@pytest.mark.parametrize("way", [*ENDS_WITH_A_RESULT, *ENDS_WITH_AN_ERROR])
async def test_whatever_happens_no_secret_and_no_word_of_the_task_is_shown(
    world: World, way: Callable[[World], Awaitable[object]]
) -> None:
    async def run() -> None:
        await way(world)

    error = await settled(run())
    assert (error is None) == (way in ENDS_WITH_A_RESULT), printed(error)
    if error is not None:
        assert isinstance(error, DualeAIError)
    log = logged(world.log)
    everywhere = "\n".join([log, reported(error), repr(pickle.dumps(error))])
    for secret in (*world.platform.every_secret, PASSWORD, "X-Amz-Signature"):
        assert secret not in everywhere

    # Two places alone hold these words. The error of the declared function stands whole in the log.
    allowed = {INPUT} if way is function_that_raises else set()
    shown = f"{log}\n{printed(error)}"
    assert {word for word in WORDS if word in shown} == allowed
    # And a developer who asks for it by its name reads the result that did not fit.
    if way is result_of_another_type:
        assert isinstance(error, ResultValidationError)
        assert error.result == {"units": ANSWER, "note": ANSWER}
