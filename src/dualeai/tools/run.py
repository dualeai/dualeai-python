"""One function that runs: its inputs are checked, then it is called, then its result is checked and written.

The same for a call of Duale AI and for one of `dualeai.testing`.
"""

import asyncio
import contextvars
import inspect
import threading
import time
import types
from collections.abc import Awaitable, Coroutine, Generator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import timedelta
from functools import partial

from pydantic import JsonValue
from typing_extensions import TypeVar

from dualeai._log import log
from dualeai.models.bridge import ToolHostResult, ToolRunError, ToolRunRelease, ToolRunSuccess
from dualeai.tool_context import ToolContext
from dualeai.tools._contract import HostedTool
from dualeai.tools.errors import another_host_asked, format_tool_error
from dualeai.tools.serialization import TooLongError, result_message, tool_success_output

T = TypeVar("T")


@dataclass(frozen=True)
class Outcome:
    """How a function ended."""

    result: ToolRunSuccess | ToolRunError | ToolRunRelease
    message: bytes
    """The same as it travels."""
    error: BaseException | None
    """What it raised."""
    seconds: float


class Running:
    """One call of a function. `outcome()` is the whole work of an asyncio task of its own."""

    def __init__(
        self, tool: HostedTool, inputs: Mapping[str, JsonValue], context: ToolContext, *, run: int, held: timedelta
    ) -> None:
        self._tool = tool
        self._name = tool.published.tool.name
        self._inputs = inputs
        self._context = context
        self._run = run
        self._held = held
        self._task: asyncio.Task[object] | None = None
        self._is_in_thread = False
        self._is_aborted = False

    def abort(self) -> None:
        """Cancel an `async def` function. Nothing can stop a plain `def`, which goes on in its thread."""
        # Once: a function that cleans up after its cancellation is not cancelled again.
        if self._is_aborted:
            return
        self._is_aborted = True
        if self._task is not None and not self._is_in_thread:
            self._task.cancel()

    async def outcome(self) -> Outcome:
        """Run the function to its end, and say how it ended. Raises nothing but a `KeyboardInterrupt`."""
        self._task = asyncio.current_task()
        started = time.monotonic()
        error: BaseException | None = None
        try:
            # Not checked again: the output is made of what the model takes, and of nothing else.
            result = ToolRunSuccess.model_construct(type="success", output=tool_success_output(await self._returned()))
            message = self._written(result)
        except KeyboardInterrupt:
            raise
        except BaseException as caught:  # noqa: BLE001 -- such as `sys.exit()`, or a panic of a library in Rust
            error = caught
            result = self._meaning(caught)
            message = self._written(result)
        return Outcome(result, message, error, time.monotonic() - started)

    def _written(self, result: ToolRunSuccess | ToolRunError | ToolRunRelease) -> bytes:
        ended = ToolHostResult(type="result", tool_call_id=self._context.tool_call_id, run=self._run, result=result)
        return result_message(self._name, ended)

    def _meaning(self, error: BaseException) -> ToolRunError | ToolRunRelease:
        if another_host_asked(error) is not None:
            return ToolRunRelease(type="release", may_have_acted=False)
        if isinstance(error, asyncio.CancelledError) and self._task is not None and self._task.cancelling() > 0:
            # Not by the function itself: its event loop ends, or nobody waits for it any more.
            return ToolRunRelease(type="release", may_have_acted=True)
        return ToolRunError(
            type="error", message=str(error) if isinstance(error, TooLongError) else format_tool_error(error)
        )

    async def _returned(self) -> object:
        """Check what the model sent, then call the function."""
        if self._is_aborted:
            # Its call ended while something held the event loop. Nothing could stop a plain `def` any more.
            raise asyncio.CancelledError
        function = self._tool.function
        arguments = self._tool.arguments(self._inputs, self._context)
        if inspect.iscoroutinefunction(function):
            value = function(**arguments)
        else:
            self._is_in_thread = True
            try:
                value = await self._in_thread(arguments)
            finally:
                self._is_in_thread = False
        # A plain function can return something to wait for, such as the one that a decorator wrote.
        if not isinstance(value, Awaitable):
            return value
        if self._is_aborted:
            if isinstance(value, Coroutine):
                value.close()
            raise asyncio.CancelledError
        return await (self._watched(value) if isinstance(value, Coroutine) else value)

    def _in_thread(self, arguments: dict[str, object]) -> asyncio.Future[object]:
        """Run a plain function in a thread of its own, which never holds the end of the process."""
        done: Future[object] = Future()
        # Its event loop can give up the wait, and this goes on.
        done.set_running_or_notify_cancel()
        context = contextvars.copy_context()

        def run() -> None:
            try:
                done.set_result(context.run(self._tool.function, **arguments))
            except (StopIteration, GeneratorExit, KeyboardInterrupt) as error:
                # A future refuses the first one. The others would end the task without its answer, or the event loop.
                failure = RuntimeError(f"The function raised {error!r}")
                failure.__cause__ = error
                done.set_exception(failure)
            except BaseException as error:  # noqa: BLE001 -- for the caller, in the other thread
                done.set_exception(error)

        # Not a pool: Python waits for each thread of a pool before it ends.
        threading.Thread(target=run, name=f"dualeai: running {self._name}", daemon=True).start()
        return asyncio.wrap_future(done)

    @types.coroutine
    def _watched(self, work: Coroutine[object, object, T]) -> Generator[object, object, T]:
        """Run a coroutine as `await` does, and name the one that holds the whole event loop: others fail for it."""
        step = partial(work.send, None)
        while True:
            started = time.monotonic()
            try:
                waits_for = step()
            except StopIteration as end:
                return end.value
            finally:
                held = time.monotonic() - started
                if held > self._held.total_seconds():
                    log.warning(
                        '"%s" held the whole event loop for %.1f s without an await. Declare it with def: the SDK then '
                        "runs it in a thread.",
                        self._name,
                        held,
                        extra={"task_id": self._context.task_id, "tool_call_id": self._context.tool_call_id},
                    )
            try:
                step = partial(work.send, (yield waits_for))
            except BaseException as error:  # noqa: BLE001 -- given to the coroutine, as `await` does
                step = partial(work.throw, error)
