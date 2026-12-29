"""Runs the declared functions for the Tasks that one SDK hands over."""

import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import threading
import time
import types
from collections.abc import Awaitable, Coroutine, Generator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Final
from uuid import UUID, uuid4

from pydantic import JsonValue
from typing_extensions import TypeVar

from dualeai._failures import for_caller
from dualeai.context import Context
from dualeai.events.client import TaskStep, call, follow_task, nothing
from dualeai.events.transport import OutgoingRequest, Target
from dualeai.exceptions import BusinessError, DualeAIError
from dualeai.models.bridge import (
    AgentRegistrationMessage,
    BridgeToolResultError,
    BridgeToolResultsRequest,
    BridgeToolResultSuccess,
    BridgeToolUseResponse,
)
from dualeai.tool_context import ToolContext, end_within
from dualeai.tools._contract import HostedTool, compile_tool
from dualeai.tools.errors import format_tool_error, shortened
from dualeai.tools.serialization import tool_success_output
from dualeai.version import __version__

log = logging.getLogger("dualeai")
T = TypeVar("T")

_LATE: Final = "The function gave no answer in time."
_STOPPED: Final = "The SDK Tool Host stopped before this function ended."


@dataclass(frozen=True)
class _Call:
    """A function to run for a Task."""

    context: Context
    tool: HostedTool
    use: BridgeToolUseResponse
    ctx: ToolContext

    @property
    def facts(self) -> dict[str, str]:
        """For the log."""
        return {"task_id": self.ctx.task_id, "tool_call_id": self.ctx.tool_call_id}

    def failed(self, message: str) -> BridgeToolResultError:
        """Tell the model why there is no result."""
        return BridgeToolResultError(type="error", tool_call_id=self.ctx.tool_call_id, message=message)


def _written_again(earlier: object, function: object) -> bool:
    """Tell a function that was corrected, such as in a notebook, from another one of the same name.

    Two objects can each have the method, and a function or a loop can make several: none of those replaces the other.
    """
    return (
        isinstance(earlier, types.FunctionType)
        and isinstance(function, types.FunctionType)
        # No method, no inner function and no `lambda`.
        and function.__qualname__.isidentifier()
        and (earlier.__module__, earlier.__qualname__) == (function.__module__, function.__qualname__)
        # A loop makes its functions from one compiled code. A cell that runs again compiles a new one.
        and inspect.unwrap(earlier).__code__ is not inspect.unwrap(function).__code__
    )


class ToolHost:
    """The declared functions, and the calls that they answer."""

    def __init__(self) -> None:
        self._tools: dict[str, HostedTool] = {}
        self._process_id: UUID | None = None
        self._last_offer: tuple[dict[str, HostedTool], float] = ({}, 0.0)
        """What it held, and when it was, on the clock of `time.monotonic()`."""
        self._remembered: set[tuple[datetime, str, str, str]] = set()
        """The calls received, each with its time limit. One that comes again, when its Task is read twice, is left
        alone."""

    def declare(self, function: object, *, name: str | None, description: str, timeout: timedelta) -> None:
        """Offer a function to the next Tasks."""
        tool = compile_tool(function, name=name, description=description, timeout=timeout)
        called = tool.published.tool.name
        earlier = self._tools.get(called)
        if earlier is not None:
            if not _written_again(earlier.function, tool.function):
                raise TypeError(f'"{called}" is declared twice: give one of them another name, with name="…".')
            log.warning('"%s" is declared again: the next calls run its new version.', called)
        self._tools[called] = tool

    # The offer

    async def offer(self, context: Context, task_id: str | None) -> None:
        """Offer the functions to the Tasks of the Agent. Does nothing without one, or when the last offer holds."""
        serving = context.serving
        while self._tools and not self._offer_holds(context.timing.offer):
            if serving.offering is None or serving.offering.done():
                # Many calls of ask() at once share one offer, which goes on when one of them is given up.
                serving.offering = context.start(
                    self._sent_offer(context), name="offering the functions", variables=contextvars.Context()
                )
            error = await context.join(serving.offering, task_id=task_id)
            if error is not None:
                raise for_caller(error, task_id)

    def _offer_holds(self, longest: timedelta) -> bool:
        offered, at = self._last_offer
        return offered == self._tools and time.monotonic() - at < longest.total_seconds()

    async def _sent_offer(self, context: Context) -> DualeAIError | None:
        """Give the outcome as a value: an error that nobody waits for any more is no news."""
        # A function can be declared while this one travels.
        tools = dict(self._tools)
        offered = [tool.published for _, tool in sorted(tools.items())]
        written = json.dumps([tool.model_dump(mode="json", by_alias=True) for tool in offered], sort_keys=True)
        # Not before: a client can be made before `os.fork()`, and each process has its own.
        self._process_id = self._process_id or uuid4()
        # Not checked here: each function was, and Duale AI says itself that there are too many of them.
        message = AgentRegistrationMessage.model_construct(
            process_id=self._process_id,
            tools=offered,
            config_hash=hashlib.sha256(written.encode()).hexdigest(),
            # The same for each try of this one offer, which Duale AI then takes once.
            manifest_publication_id=uuid4(),
            time=datetime.now(UTC),
            sdk_version=__version__,
        )

        def request(target: Target) -> OutgoingRequest:
            body = message.model_copy(update={"agent_id": target.agent_id})
            return OutgoingRequest(
                "POST",
                "/v1/hpke/agent/registration",
                body.model_dump_json(by_alias=True, exclude_unset=True).encode(),
                None,
            )

        try:
            await call(context, "http-bridge", request, read=nothing, task_id=None, patient=False)
        except DualeAIError as error:
            return error
        self._last_offer = (tools, time.monotonic())
        return None

    async def _offer_again(self, context: Context) -> None:
        """Repeat the offer while a Task runs: Duale AI forgets the functions after some minutes."""
        while True:
            try:
                # Twice in the time that an offer holds, so that none is much older.
                await context.pause(context.timing.offer / 2)
                if not context.serving.readers:
                    return
                await self.offer(context, None)
            except DualeAIError as error:
                if context.closed:
                    return
                log.warning(
                    "The functions could not be offered again: Duale AI forgets them after some minutes. %s",
                    error,
                    extra={"trace_id": error.trace_id},
                )

    # The calls

    def serve(self, context: Context, task_id: str) -> None:
        """Answer the calls of one Task until its end, if a function is declared by now."""
        if not self._tools:
            return
        serving, now = context.serving, context.transport.now()
        for one in list(self._remembered):
            if one[0] <= now:
                self._remembered.discard(one)
        # The functions see the `ContextVar` that was set before `ask()`.
        reader = context.start(
            self._serve(context, task_id),
            name=f"answering the calls of Task {task_id}",
            variables=contextvars.copy_context(),
        )
        serving.readers.add(reader)
        reader.add_done_callback(serving.readers.discard)
        if serving.repeating is None or serving.repeating.done():
            serving.repeating = context.start(
                self._offer_again(context), name="offering the functions again", variables=contextvars.Context()
            )

    async def _serve(self, context: Context, task_id: str) -> None:
        def on_step(step: TaskStep) -> None:
            if isinstance(step, BridgeToolUseResponse):
                self._receive(context, task_id, step)

        try:
            # An outage does not end this reading: nothing would start it again.
            await follow_task(context, task_id, on_step, patient=True)
        except DualeAIError as error:
            if not context.closed:
                log.error(
                    "The calls of a Task can no longer be read. %s",
                    error,
                    extra={"task_id": task_id, "trace_id": error.trace_id},
                )
            return
        # Nobody waits any more for what still runs.
        for work, ctx in context.serving.calls.items():
            if ctx.task_id == task_id:
                work.cancel()

    def _receive(self, context: Context, task_id: str, use: BridgeToolUseResponse) -> None:
        # Without a time limit, the call is for a Tool that Duale AI runs itself.
        if use.deadline_at is None:
            return
        facts = {"task_id": task_id, "tool_call_id": use.tool_call_id}
        tool = self._tools.get(use.name)
        if tool is None:
            log.warning(
                'A Task called "%s", which this SDK Tool Host does not declare: another one uses the same Agent. This '
                "one declares %s.",
                use.name,
                ", ".join(sorted(self._tools)),
                extra=facts,
            )
            return
        now = context.transport.now()
        # The model can give one ID to two calls of a Task. The time limit tells them apart, and is the same for a
        # repeat.
        key = (use.deadline_at, task_id, use.tool_call_id, use.name)
        if key in self._remembered:
            return
        if use.deadline_at <= now:
            log.debug(
                'A call of "%s" came after its time limit, such as one of before a restart.', use.name, extra=facts
            )
            return
        self._remembered.add(key)
        left = min(tool.timeout, use.deadline_at - now)
        ctx = ToolContext(task_id=task_id, tool_call_id=use.tool_call_id, timeout=left)
        work = context.start(
            _answer(_Call(context, tool, use, ctx)),
            name=f"calling {use.name} for Task {task_id}",
            # Its own copy: what one call sets, no other one sees.
            variables=contextvars.copy_context(),
        )
        context.serving.calls[work] = ctx
        work.add_done_callback(context.serving.calls.pop)

    # The end

    async def close(self, context: Context) -> None:
        """Take no new call, let the functions that run in this event loop finish, then answer for the others."""
        serving, timing = context.serving, context.timing
        for reader in serving.readers:
            reader.cancel()
        for ctx in serving.calls.values():
            end_within(ctx, timing.close)
        if serving.calls:
            await asyncio.wait(serving.calls, timeout=timing.close.total_seconds())
        if not serving.stopped.done():
            serving.stopped.set_result(None)
        if serving.calls:
            await asyncio.wait(serving.calls, timeout=timing.last_answer.total_seconds())


async def _answer(asked: _Call) -> None:
    """Run the function, then send what the model reads."""
    context, name = asked.context, asked.use.name
    started = time.monotonic()
    until = context.loop.time() + asked.ctx.remaining_seconds() + context.timing.last_answer.total_seconds()
    result = await _result_of(asked)

    async def send(one: BridgeToolResultSuccess | BridgeToolResultError) -> None:
        request = BridgeToolResultsRequest(type="tool_results", task_id=asked.ctx.task_id, tool_results=[one])
        body = request.model_dump_json(by_alias=True, exclude_unset=True).encode()
        await call(
            context,
            "http-bridge",
            lambda target: OutgoingRequest("POST", target.tasks_path, body, None),
            read=nothing,
            task_id=asked.ctx.task_id,
            patient=True,
        )

    try:
        # The function ran, and does not run again: its answer is tried for as long as Duale AI takes it.
        async with asyncio.timeout_at(until):
            try:
                await send(result)
            except BusinessError as error:
                if isinstance(result, BridgeToolResultError):
                    raise
                # Such as a result that is too long. Without this answer, the model would wait until the time limit.
                await send(asked.failed(shortened(f"The function ended, but its result was refused: {error}")))
    except TimeoutError:
        log.error('The answer of "%s" could not be sent in time.', name, extra=asked.facts)
    except DualeAIError as error:
        if not context.closed:
            log.error(
                'The answer of "%s" could not be sent. %s',
                name,
                error,
                extra={**asked.facts, "trace_id": error.trace_id},
            )
    else:
        log.info('"%s" answered in %.1f s.', name, time.monotonic() - started, extra=asked.facts)


async def _result_of(asked: _Call) -> BridgeToolResultSuccess | BridgeToolResultError:
    """Run the function until its time limit, or until the SDK stops waiting for it."""
    name, stopped = asked.use.name, asked.context.serving.stopped
    function = asked.context.start(_run(asked), name=f"running {name}", variables=contextvars.copy_context())
    try:
        # Not `await function`: one that ignores its cancellation must not hold the answer.
        await asyncio.wait(
            {function, stopped}, timeout=asked.ctx.remaining_seconds(), return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        if not function.done():
            function.add_done_callback(partial(_ended_late, asked))
            # A plain `def` goes on in its thread.
            function.cancel()
    if not function.done():
        message = _STOPPED if stopped.done() else _LATE
        log.error('"%s" gave no answer. %s', name, message, extra=asked.facts)
        return asked.failed(message)
    try:
        output = function.result()
        return BridgeToolResultSuccess(type="success", tool_call_id=asked.ctx.tool_call_id, output=output)
    except BaseException as error:  # noqa: BLE001 -- such as a panic of a library in Rust
        # Without an answer, the model would wait until the time limit.
        _log_failure(asked, error)
        return asked.failed(format_tool_error(error))


def _log_failure(asked: _Call, error: BaseException) -> None:
    """Write the whole error. Its lines begin at the function: the ones of this package say nothing to its author."""
    log.error('"%s" failed.', asked.use.name, exc_info=(type(error), error, _own_lines(error)), extra=asked.facts)


def _ended_late(asked: _Call, function: asyncio.Task[str | dict[str, JsonValue]]) -> None:
    """The model reads no more of it, but the error can say why the function was late."""
    error = None if function.cancelled() else function.exception()
    if error is not None:
        _log_failure(asked, error)


async def _run(asked: _Call) -> str | dict[str, JsonValue]:
    """Check what the model sent, call the function, and write what it returns."""
    function = asked.tool.function
    arguments = asked.tool.arguments(asked.use.input, asked.ctx)
    if inspect.iscoroutinefunction(function):
        value = function(**arguments)
    else:
        value = await _in_thread(asked, arguments)
    # A plain function can return something to wait for, such as the one that a decorator wrote.
    if isinstance(value, Coroutine):
        value = await _watched(asked, value)
    elif isinstance(value, Awaitable):
        value = await value
    return tool_success_output(value)


def _in_thread(asked: _Call, arguments: dict[str, object]) -> asyncio.Future[object]:
    """Run a plain function in a thread of its own, which never holds the end of the process."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[object] = loop.create_future()
    context = contextvars.copy_context()

    def settle(value: object, error: BaseException | None) -> None:
        if done.done():
            # Nobody waits any more after the time limit.
            if error is not None:
                _log_failure(asked, error)
        elif error is None:
            done.set_result(value)
        else:
            done.set_exception(error)

    def run() -> None:
        value, failure = None, None
        try:
            value = context.run(asked.tool.function, **arguments)
        except Exception as error:  # noqa: BLE001 -- for the caller, in the other thread
            # A future refuses `StopIteration`.
            failure = _as_failure(error) if isinstance(error, StopIteration) else error
        except BaseException as error:  # noqa: BLE001 -- such as `sys.exit()`, which ends no process from a thread
            failure = _as_failure(error)
        with suppress(RuntimeError):
            # The event loop can be closed already: nobody waits for this thread.
            loop.call_soon_threadsafe(settle, value, failure)

    # Not a pool: Python waits for each thread of a pool before it ends.
    threading.Thread(target=run, name=f"dualeai: running {asked.use.name}", daemon=True).start()
    return done


def _as_failure(error: BaseException) -> RuntimeError:
    failure = RuntimeError(f"The function raised {error!r}")
    failure.__cause__ = error
    return failure


@types.coroutine
def _watched(asked: _Call, work: Coroutine[object, object, T]) -> Generator[object, object, T]:
    """Run a coroutine as `await` does, and name the one that holds the whole event loop: others would fail for it."""
    step = partial(work.send, None)
    while True:
        started = time.monotonic()
        try:
            waits_for = step()
        except StopIteration as end:
            return end.value
        finally:
            held = time.monotonic() - started
            if held > asked.context.timing.held.total_seconds():
                log.warning(
                    '"%s" held the whole event loop for %.1f s without an await. Declare it with def: the SDK then '
                    "runs it in a thread.",
                    asked.use.name,
                    held,
                    extra=asked.facts,
                )
        try:
            step = partial(work.send, (yield waits_for))
        except BaseException as error:  # noqa: BLE001 -- given to the coroutine, as `await` does
            step = partial(work.throw, error)


def _own_lines(error: BaseException) -> types.TracebackType | None:
    """Skip the lines of this package. Nothing is left when the package itself refused the call."""
    trace = error.__traceback__
    while trace is not None and str(trace.tb_frame.f_globals.get("__name__")).startswith("dualeai."):
        trace = trace.tb_next
    return trace
