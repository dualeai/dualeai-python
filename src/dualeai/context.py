"""The waits of the SDK, and what its parts share in one event loop."""

import asyncio
import contextvars
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from typing_extensions import TypeVar

from dualeai._failures import closed_error, silent
from dualeai.events.transport import Transport

T = TypeVar("T")


@dataclass(frozen=True, kw_only=True)
class HostTiming:
    """The waits of an SDK Tool Host. After 10 seconds without a sign of life, Duale AI gives its calls to another."""

    busy: timedelta
    """Between two heartbeats of a host with a call, which it has from its confirmation to its receipt, or with a
    registration that Duale AI has not accepted yet."""
    idle: timedelta
    """The same, for any other host."""
    dead: timedelta
    """When nothing comes from Duale AI for this long after a heartbeat, another connection takes the place of this
    one."""
    dead_large: timedelta
    """The same, while long messages leave or have no answer yet: on a slow line, they hold the heartbeat back."""
    mute: timedelta
    """When the event loop of a `serve_tools()` does not answer for this long, its host is offered no new call, except
    those of an `ask()`. A function that ends this soon after its time limit was cancelled in time."""
    open: timedelta
    """For each step that opens a connection."""
    open_late: timedelta
    """For the WebSocket, from the third try on."""
    tries: tuple[timedelta, ...]
    """From the start of a try that failed, or from the end of a connection that Duale AI closed with a problem or that
    was cut before any answer, to the next one: by the number of failures in a row, the last for all that follow."""
    spread: timedelta
    """The random part of this wait, from the third failure on. It spreads the hosts that failed together."""
    accept: timedelta
    """For Duale AI to accept a registration. Otherwise, `ask()` or `serve_tools()` raises: a wrong release then fails
    at its start, and the hosts that work stay."""
    back_busy: tuple[timedelta, timedelta]
    """Before a new connection in place of one that was cut, at random between the two, which spreads the hosts. For one
    with a call, or with a registration that Duale AI has not accepted yet."""
    back_idle: tuple[timedelta, timedelta]
    """The same, for any other host."""
    stop: timedelta
    """For the functions that still run after a signal, or once Duale AI refuses their host. Docker ends a process 10
    seconds after its signal."""
    linger: timedelta
    """How long the connection stays once no function is offered any more: the next `ask()` does not wait for another
    one. Its heartbeats keep it in use for the network, and find a dead one."""
    receipts: timedelta
    """For the receipts of the last results."""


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
    """Between two texts to a page. Each holds the whole text: one for each piece of it would weigh far more. The end of
    the Task does not wait for it."""
    close: timedelta
    """For the functions that still run when `close()` is called. Kubernetes ends a process after 30 seconds."""
    held: timedelta
    """An `async def` function that runs this long without an `await` holds the whole event loop: a warning names it."""
    host: HostTiming


TIMING: Final = Timing(
    attempts=5,
    call=timedelta(seconds=75),
    silence=timedelta(seconds=60),
    first_wait=timedelta(seconds=1),
    last_wait=timedelta(seconds=10),
    crowded_wait=timedelta(seconds=10),
    document_poll=timedelta(seconds=5),
    step=timedelta(milliseconds=100),
    close=timedelta(seconds=20),
    held=timedelta(seconds=1),
    host=HostTiming(
        busy=timedelta(seconds=3),
        idle=timedelta(seconds=20),
        dead=timedelta(seconds=2),
        dead_large=timedelta(seconds=5),
        mute=timedelta(seconds=1),
        open=timedelta(seconds=3),
        open_late=timedelta(seconds=5),
        tries=tuple(timedelta(seconds=wait) for wait in (1, 1, 2, 4, 7)),
        spread=timedelta(seconds=1),
        accept=timedelta(seconds=30),
        back_busy=(timedelta(0), timedelta(seconds=2)),
        back_idle=(timedelta(seconds=5), timedelta(seconds=15)),
        stop=timedelta(seconds=8),
        linger=timedelta(minutes=2),
        receipts=timedelta(seconds=3),
    ),
)


_LAST_WORDS: Final = timedelta(seconds=5)
"""For background work that ends. A declared function can refuse to."""


_PARTS_AT_ONCE: Final = 6
"""How many parts travel at once, for all the calls of one event loop. `_AT_ONCE` of `attachments.py` bounds the files
of one call."""


class Limit:
    """The end of one wait. `close()` or a signal brings it forward."""

    def __init__(self, timeout: asyncio.Timeout) -> None:
        self.delay = timedelta(0)
        self.is_given_up = False
        """The client ends it, and not the time."""
        self._timeout = timeout

    def within(self, delay: timedelta) -> None:
        """End the wait when this is not called again within `delay`."""
        # Its end is otherwise set to now already.
        if not self.is_given_up:
            self.delay = delay
            self._timeout.reschedule(asyncio.get_running_loop().time() + delay.total_seconds())

    def give_up(self) -> None:
        """End the wait now."""
        self.is_given_up = True
        if not self._timeout.expired():
            self._timeout.reschedule(asyncio.get_running_loop().time())


class Context:
    """What every part of one SDK shares in one event loop: its connections, its background work and its waits."""

    def __init__(self, client: "Contexts", transport: Transport, timing: Timing) -> None:
        self.client = client
        """Tells whether the client is closed. Also held for this: Python ends the work of a client that nobody holds,
        and Duale AI can still call the functions that it offered to a Task."""
        self.transport = transport
        self.timing = timing
        self.closed = False
        self.loop = asyncio.get_running_loop()
        self.part_turns = asyncio.Semaphore(_PARTS_AT_ONCE)
        """For the parts of files, whichever call they belong to."""
        self._waits: dict[Limit, asyncio.Future[None]] = {}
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
        """End what waits inside at `close()` or a signal, or as its `Limit` says, with an error of the SDK."""
        if self.closed:
            raise closed_error(None)
        timeout = asyncio.timeout(None)
        limit = Limit(timeout)
        try:
            async with timeout:
                self._waits[limit] = self.loop.create_future()
                try:
                    yield limit
                finally:
                    self._waits.pop(limit).set_result(None)
        except TimeoutError:
            if not timeout.expired():
                raise
        else:
            return
        raise closed_error(None) if limit.is_given_up else silent(limit.delay)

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

    def interrupt(self) -> None:
        """End every call that waits now, as `close()` does. The next ones work."""
        for limit in self._waits:
            limit.give_up()

    def end_waits(self) -> None:
        """End every call that still waits, and refuse the next ones."""
        self.closed = True
        self.interrupt()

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
            context = Context(self, self._connect(), self.timing)
            end = self._until_loop_ends(loop, context)
            self._open[loop] = (context, end)
            await anext(end)
        return self._open[loop][0]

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
