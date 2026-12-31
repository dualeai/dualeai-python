"""The waits of the SDK, and what its parts share in one event loop."""

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Final

from typing_extensions import TypeVar

from dualeai._failures import closed_error, silent
from dualeai.events.transport import Transport
from dualeai.exceptions import DualeAIError
from dualeai.tool_context import ToolContext

T = TypeVar("T")


@dataclass(frozen=True, kw_only=True)
class Timing:
    """The waits of the SDK. `dualeai.testing` has shorter ones."""

    attempts: int
    """Tries of one call, and connections in a row that bring nothing, before an error."""
    call: timedelta
    """For each try of a call that is not a stream. Longer than the time after which Duale AI gives up a read: its
    answer then says so, and the read is not sent again."""
    silence: timedelta
    """Without a sign of life, a stream is opened again. The same for a file that the storage does not take."""
    first_wait: timedelta
    """The wait doubles from the first to the last, with a random part."""
    last_wait: timedelta
    crowded_wait: timedelta
    """At least this long after "too many requests" that gives no wait."""
    document_poll: timedelta
    """The longest wait between two reads of a document that is not ready. The first waits are shorter."""
    step: timedelta
    """Between two messages to a page. Each holds the whole text: one for each piece of it would weigh far more."""
    offer: timedelta
    """Duale AI forgets the Tools 240 seconds after the last offer. They are offered again once this has passed, which
    leaves time for another try."""
    close: timedelta
    """For the functions that still run when `close()` is called. Kubernetes ends a process after 30 seconds."""
    last_answer: timedelta
    """For an answer that starts to travel at the time limit, and for those that `close()` gives in place of a
    function."""
    held: timedelta
    """An `async def` function that runs this long without an `await` holds the whole event loop: a warning names it."""


TIMING: Final = Timing(
    attempts=5,
    call=timedelta(seconds=75),
    silence=timedelta(seconds=60),
    first_wait=timedelta(seconds=1),
    last_wait=timedelta(seconds=10),
    crowded_wait=timedelta(seconds=10),
    document_poll=timedelta(seconds=5),
    step=timedelta(milliseconds=100),
    offer=timedelta(seconds=100),
    close=timedelta(seconds=20),
    last_answer=timedelta(seconds=5),
    held=timedelta(seconds=1),
)


_LAST_WORDS: Final = timedelta(seconds=5)
"""For background work that ends. A declared function can refuse to."""


_PARTS_AT_ONCE: Final = 6
"""How many parts travel at once, for all the calls of one event loop. `_AT_ONCE` of `attachments.py` bounds the files
of one call."""


class Limit:
    """The end of one wait. `close()` brings it forward."""

    def __init__(self, context: "Context", timeout: asyncio.Timeout) -> None:
        self.delay = timedelta(0)
        self._context = context
        self._timeout = timeout

    def within(self, delay: timedelta) -> None:
        """End the wait when this is not called again within `delay`."""
        # After `close()`, the end is already set to now.
        if not self._context.closed:
            self.delay = delay
            self._timeout.reschedule(asyncio.get_running_loop().time() + delay.total_seconds())


@dataclass
class Serving:
    """The declared functions, as they serve Tasks in one event loop."""

    stopped: asyncio.Future[None]
    """Done when the SDK closes and the functions had their time."""
    readers: set[asyncio.Task[None]] = field(default_factory=set)
    """One for each Task."""
    calls: dict[asyncio.Task[None], ToolContext] = field(default_factory=dict)
    """Each runs a function, then sends its answer."""
    offering: asyncio.Task[DualeAIError | None] | None = None
    repeating: asyncio.Task[None] | None = None
    """One for all the Tasks: it repeats the offer while one of them runs."""


class Context:
    """What every part of one SDK shares in one event loop: its connections, its background work and its waits."""

    def __init__(self, transport: Transport, timing: Timing) -> None:
        self.transport = transport
        self.timing = timing
        self.closed = False
        self.loop = asyncio.get_running_loop()
        self.part_turns = asyncio.Semaphore(_PARTS_AT_ONCE)
        """For the parts of files, whichever call they belong to."""
        self.serving = Serving(self.loop.create_future())
        self._waits: dict[asyncio.Timeout, asyncio.Future[None]] = {}
        """Each wait, with what is done once its call has left it."""
        self._tasks: set[asyncio.Task[object]] = set()

    def start(
        self, work: Coroutine[object, object, T], *, name: str, variables: contextvars.Context
    ) -> asyncio.Task[T]:
        """Start background work. `name` shows in the tools of Python, such as a debugger.

        `variables` is an empty context for the work of the SDK itself, and a copy of the caller's for what serves a
        Task: the declared functions see the `ContextVar` that was set before `ask()`.
        """
        task = self.loop.create_task(work, name=f"dualeai: {name}", context=variables)
        # asyncio keeps only a weak reference to a task.
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    @asynccontextmanager
    async def wait(self) -> AsyncGenerator[Limit, None]:
        """End what waits inside when `close()` is called, or as its `Limit` says, with an error of the SDK."""
        if self.closed:
            raise closed_error(None)
        timeout = asyncio.timeout(None)
        limit = Limit(self, timeout)
        try:
            async with timeout:
                self._waits[timeout] = self.loop.create_future()
                try:
                    yield limit
                finally:
                    self._waits.pop(timeout).set_result(None)
        except TimeoutError:
            if not timeout.expired():
                raise
        else:
            return
        raise closed_error(None) if self.closed else silent(limit.delay)

    async def pause(self, delay: timedelta) -> None:
        """Wait between two requests."""
        async with self.wait():
            await asyncio.sleep(delay.total_seconds())

    async def join(self, work: asyncio.Task[T], *, task_id: str | None) -> T:
        """Wait for background work, which goes on when this wait is given up."""
        await asyncio.wait({work})
        if work.cancelled():
            # Only `close()` ends it that way.
            raise closed_error(task_id)
        return work.result()

    def end_waits(self) -> None:
        """End every call that still waits, and refuse the next ones."""
        self.closed = True
        for timeout in self._waits:
            if not timeout.expired():
                timeout.reschedule(self.loop.time())

    async def close(self) -> None:
        """End the waits, then the background work, then the connections."""
        self.end_waits()
        try:
            tasks = self._tasks - {asyncio.current_task()}
            for task in tasks:
                task.cancel()
            # A call that still waits would see its connection close, and raise an error of the HTTP library.
            ending = {*tasks, *self._waits.values()}
            if ending:
                # Not `gather`: it raises the cancellation of the work as if it were our own, and has no time limit.
                await asyncio.wait(ending, timeout=_LAST_WORDS.total_seconds())
        finally:
            await self.transport.close()


class Contexts:
    """The contexts of one SDK: one for each event loop, since a connection belongs to the loop that opened it.

    Only plain values, and no lock: a client that is made when a file is imported works in each thread, and after
    `os.fork()`.
    """

    def __init__(self, connect: Callable[[], Transport], timing: Timing) -> None:
        self.timing = timing
        self._connect = connect
        self._open: dict[asyncio.AbstractEventLoop, tuple[Context, AsyncGenerator[None, None]]] = {}
        self.refused = False

    async def current(self, *, task_id: str | None) -> Context:
        """Give the context of the running loop. The first call makes it. After `close()`, the error has `task_id`."""
        if self.refused:
            raise closed_error(task_id)
        loop = asyncio.get_running_loop()
        if loop not in self._open:
            context = Context(self._connect(), self.timing)
            end = self._until_loop_ends(loop, context)
            self._open[loop] = (context, end)
            await anext(end)
        return self._open[loop][0]

    def here(self) -> Context | None:
        """Give the context of the running loop, if a call made one."""
        context, _ = self._open.get(asyncio.get_running_loop(), (None, None))
        return context

    async def _until_loop_ends(self, loop: asyncio.AbstractEventLoop, context: Context) -> AsyncGenerator[None, None]:
        """Close a context that nobody closed: `asyncio.run()` ends every open generator before its loop."""
        try:
            yield
        finally:
            self._open.pop(loop, None)
            await context.close()

    def refuse(self) -> None:
        """Refuse every new call. Those that run go on."""
        self.refused = True

    async def close(self) -> None:
        """Close the context of the running loop, and end the calls that wait in the others."""
        own = self._open.pop(asyncio.get_running_loop(), None)
        for loop, (context, _) in list(self._open.items()):
            # That loop closes its own connections when it ends. One that was closed by hand waits for nothing.
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(context.end_waits)
        if own is not None:
            await own[1].aclose()
