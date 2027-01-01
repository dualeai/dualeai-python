"""Functions that an SDK of the test offers, and the calls that the model makes of them."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from types import EllipsisType

import pytest
from pydantic import JsonValue

from dualeai import DualeAISDK, ToolContext
from dualeai.context import Timing
from tests.support.live_task import TASKS, LiveTask, until
from tests.support.platform import Platform, Received, Reply
from tests.support.shared import QUICK, sdk_on
from tests.support.tool_calls import Run, ToolCalls

TASK = "order-1042"
LONG = timedelta(minutes=1)
"""A time limit that no test reaches."""
CLOSING = replace(QUICK, close=timedelta(seconds=1))
"""A function that the test left open does not hold its end."""
UNITS = {"type": "success", "output": "3 units"}
"""What the model reads of a function that gave this text."""


@dataclass
class Desk:
    """An SDK with a service token of the Agent `stock-desk`, on a platform that accepts every Task."""

    sdk: DualeAISDK
    platform: Platform
    log: pytest.LogCaptureFixture
    timing: Timing
    others: list[DualeAISDK] = field(default_factory=list)
    tasks: dict[str, LiveTask] = field(default_factory=dict)
    """Every Task that was handed over."""

    @property
    def tool_calls(self) -> ToolCalls:
        """The side of Duale AI."""
        return self.platform.tool_calls

    def another(
        self,
        *,
        token: str | None = None,
        agent_id: str = "stock-desk",
        trusted_roots_file: Path | EllipsisType = ...,
        max_concurrent_tools: int = 100,
    ) -> DualeAISDK:
        """Make another SDK of the same process."""
        self.others.append(
            sdk_on(
                self.platform,
                self.timing,
                token=token,
                agent_id=agent_id,
                trusted_roots_file=trusted_roots_file,
                max_concurrent_tools=max_concurrent_tools,
            )
        )
        return self.others[-1]

    async def offer(
        self,
        inputs: Mapping[str, JsonValue] | None = None,
        *,
        tool: str = "lookup",
        task_id: str = TASK,
        agent_id: str = "stock-desk",
        limit: timedelta = LONG,
        tool_call_id: str | EllipsisType = ...,
        number: int = 1,
    ) -> Run:
        """Give one run of a function to the host that serves it, once there is one."""
        return await self.tool_calls.offer(
            tool,
            inputs or {},
            task_id=task_id,
            agent_id=agent_id,
            limit=limit,
            tool_call_id=tool_call_id,
            number=number,
        )

    async def end(self, task_id: str = TASK) -> None:
        """End a Task, and wait until nobody reads it."""
        self.tasks[task_id].complete()
        await until(lambda: self.tasks[task_id].readers == 0)

    def lines(self, least: int = logging.INFO) -> list[str]:
        """What the log says of the host and its calls so far. A thread of its own writes most lines: wait for them."""
        records = [one for one in self.log.records if one.levelno >= least]
        # The server of the platform has its own word on a WebSocket.
        texts = [one.getMessage() for one in records if one.name != "aiohttp.websocket"]
        return [text for text in texts if not text.startswith("Task ")]

    def problems(self) -> list[logging.LogRecord]:
        """What the log says beside the good news."""
        return [record for record in self.log.records if record.levelno > logging.INFO]

    async def close(self) -> None:
        """Close every SDK. What they did is in the log by then."""
        await asyncio.gather(*(one.close() for one in (self.sdk, *self.others)))


@asynccontextmanager
async def a_desk(
    platform: Platform, caplog: pytest.LogCaptureFixture, timing: Timing = CLOSING
) -> AsyncGenerator[Desk]:
    """Give an SDK, and close every one of the test."""
    caplog.set_level(logging.DEBUG, "dualeai")
    desk = Desk(sdk_on(platform, timing), platform, caplog, timing)

    def take(request: Received) -> Reply:
        body = request.body
        assert isinstance(body, dict)
        if body["task_id"] not in desk.tasks:
            desk.tasks[body["task_id"]] = LiveTask(platform, body["task_id"])
        return Reply(202)

    platform.on("http-bridge", "POST", TASKS, take)
    try:
        yield desk
    finally:
        # Whatever the test did to the connection, the hosts can now say goodbye.
        platform.intercept(lambda _: None)
        platform.tool_calls.cut()
        platform.tool_calls.is_silent = False
        await desk.close()


@contextmanager
def a_log_that_raises() -> Generator[None]:
    """A handler as a customer can have one: its filter reads what is not there, such as the request of a page."""

    def fault(_: logging.LogRecord) -> bool:
        raise LookupError("No request here")

    handler, log = logging.StreamHandler(), logging.getLogger("dualeai")
    handler.addFilter(fault)
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)


@contextmanager
def a_record_that_raises() -> Generator[None]:
    """A record factory with the same fault."""

    def fault(*_: object, **__: object) -> logging.LogRecord:
        raise LookupError("No request here")

    earlier = logging.getLogRecordFactory()
    logging.setLogRecordFactory(fault)
    try:
        yield
    finally:
        logging.setLogRecordFactory(earlier)


def declare(
    sdk: DualeAISDK, function: Callable[..., object], *, name: str = "lookup", description: str = "Look."
) -> None:
    """Declare a function."""
    sdk.tool(name=name, description=description, timeout=LONG)(function)


async def answered(run: Run) -> dict[str, JsonValue]:
    """Wait for how a run ended, and give it."""
    await until(lambda: run.results)
    return run.results[0]


def release(*, may_have_acted: bool) -> dict[str, object]:
    """How a host gives a call back."""
    return {"type": "release", "may_have_acted": may_have_acted}


class Held:
    """A function that runs until the test ends it, or until its call is cancelled."""

    def __init__(self) -> None:
        self.starts = 0
        self.cancelled = 0
        self.contexts: list[ToolContext] = []
        self.ends = asyncio.Event()
        self.ignores_the_cancellation = False
        """Goes on after the first cancellation of a call."""

    async def run(self, ctx: ToolContext) -> str:
        """Do the work of the function."""
        self.starts += 1
        self.contexts.append(ctx)
        goes_on = self.ignores_the_cancellation
        while not self.ends.is_set():
            try:
                await self.ends.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                if not goes_on:
                    raise
                # The next one is the end of a test that failed: its event loop would wait for this for ever.
                goes_on = False
        return "3 units"
