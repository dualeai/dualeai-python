"""What this process says to Duale AI as an SDK Tool Host, for one service token.

It has a thread of its own, so that a function that keeps the event loop of the customer busy does not make a healthy
host look dead. Only code that holds the lock of Python itself, such as one long regular expression, still can. The
thread alone changes the state of every registration and of every call, so none of them needs a lock: the event loops of
the functions post to it.
"""

import asyncio
import atexit
import contextvars
import errno
import math
import os
import random
import re
import socket
import threading
import time
from collections import deque
from collections.abc import AsyncGenerator, Callable, Coroutine, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from datetime import timedelta
from functools import partial
from http import HTTPStatus
from typing import Final, ParamSpec, TypeVar, get_args
from uuid import uuid4
from weakref import WeakSet

from pydantic import BaseModel, SecretStr

from dualeai._failures import CHECK_THE_AGENT, ClockError, answer_error, unreachable
from dualeai._log import Writer, log
from dualeai._platform_token import CREDENTIAL_TIMING, Credentials
from dualeai._wire import most_characters, read_wire_model, wire_bytes
from dualeai.config import Config, TrustedRoots
from dualeai.context import HostTiming
from dualeai.events.websocket import PIECE_BYTES, HostConnector
from dualeai.exceptions import BusinessError, ConfigurationError, DualeAIAuthError, DualeAIError
from dualeai.models.bridge import (
    ToolHostClosed,
    ToolHostConfirm,
    ToolHostHeartbeat,
    ToolHostHeartbeatAnswer,
    ToolHostHeartbeatRequest,
    ToolHostHello,
    ToolHostInstruction,
    ToolHostOffer,
    ToolHostReceipt,
    ToolHostRegister,
    ToolHostRegistered,
    ToolHostResult,
    ToolHostSlots,
    ToolHostStart,
    ToolHostStop,
    ToolHostUnregister,
    ToolRegistration,
    ToolRun,
    ToolRunEndReason,
    ToolRunRelease,
    ToolRunSuccess,
)
from dualeai.models.problem_details import ProblemDetails
from dualeai.tool_context import TaskParticipant, ToolContext, end_within
from dualeai.tools.calls import Call, Registration, State
from dualeai.tools.lines import LOST, limit
from dualeai.tools.link import Beat, Ending, Link
from dualeai.tools.run import Outcome
from dualeai.tools.serialization import MOST_BYTES

P = ParamSpec("P")
T = TypeVar("T")

_SAID_AFTER: Final = 3
"""An outage lasts from this many failures in a row: before, most pass by themselves. From this try on, the WebSocket
has more time, each wait has a random part, and a host that worked before says so in the log."""

_SOON: Final = timedelta(seconds=1)
"""For what must not hold the process for long: the last log lines and the goodbye of a host, and the thread before
`os.fork()`."""

_EXCHANGES: Final[dict[tuple[str, SecretStr, tuple[str, ...]], "Exchange"]] = {}
"""One for each address, service token and trusted roots of the process, for all its clients: Duale AI sees one host. A
client never uses the connection of one that trusts other roots. The fingerprints name the roots: the same ones can be
in two files."""
_LEFT: Final[list["Exchange"]] = []
"""Those of the parent of a forked process. They are never used, nor taken apart: their connections are the parent's."""
_TURN: Final = threading.Lock()
"""No exchange ends as unused while a client registers with it."""


def register(client: object, registration: Registration, config: Config, timing: HostTiming) -> "Exchange":
    """Offer functions of a client, with the exchange of its service token. The first client starts it."""
    key = (config.endpoint, config.token, config.roots.fingerprints)
    with _TURN:
        exchange = _EXCHANGES.get(key)
        if exchange is None:
            # A client can go without `close()`.
            _end_unused()
            exchange = _EXCHANGES[key] = Exchange(config.endpoint, config.token, config.roots, timing)
        exchange.clients.add(client)
        exchange.register(registration)
    return exchange


def leave(client: object) -> list[Future[None]]:
    """End each exchange whose last client this was. Each result comes as `Exchange.end()` says."""
    with _TURN:
        for exchange in list(_EXCHANGES.values()):
            exchange.clients.discard(client)
        return _end_unused()


def _end_unused() -> list[Future[None]]:
    """End each exchange that has no client."""
    # A thread that ends by itself takes its own out at any moment.
    unused = {key: exchange for key, exchange in _EXCHANGES.copy().items() if not exchange.clients}
    for key in unused:
        _EXCHANGES.pop(key, None)
    return [exchange.end() for exchange in unused.values()]


@atexit.register
def _say_the_rest() -> None:
    """Let what still waits leave when the process ends without `close()`."""
    with _TURN:
        said = [exchange.say_the_rest() for exchange in _EXCHANGES.copy().values()]
    wait(said, timeout=_SOON.total_seconds())


class _Threads(ThreadPoolExecutor):
    """Gives each lookup of a name, and each start of an encryption, a thread of its own. Python waits for those of a
    pool before it ends the process."""

    def submit(self, fn: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> Future[T]:
        """Do something that waits."""
        done: Future[T] = Future()
        # The one that waits can give up, and this goes on.
        done.set_running_or_notify_cancel()

        def run() -> None:
            try:
                value = fn(*args, **kwargs)
            except BaseException as error:  # noqa: BLE001 -- for the one that waits
                done.set_exception(error)
            else:
                done.set_result(value)

        thread = threading.Thread(target=run, name="dualeai: opening a connection", daemon=True)
        _spare_from_debugger(thread)
        try:
            thread.start()
        except RuntimeError as error:
            # The system refuses one more thread. This try fails as any other, and a later one can pass.
            done.set_exception(OSError(errno.EAGAIN, str(error)))
        return done


class Exchange:
    """The host that this process is, for one service token. It lives until its last client is closed, or a fault."""

    def __init__(self, endpoint: str, token: SecretStr, roots: TrustedRoots, timing: HostTiming) -> None:
        self._endpoint, self._token, self._roots = endpoint, token, roots
        self._timing = timing
        self._runner = asyncio.Runner(loop_factory=asyncio.new_event_loop)
        self._loop = self._runner.get_loop()
        self.clients: WeakSet[object] = WeakSet()
        """Those that are not closed. One that nobody holds any more counts no more."""

        # The thread alone touches what follows.
        self._process_id = uuid4()
        # Duale AI refuses an empty name, and one that is too long.
        self._machine_name = socket.gethostname()[: most_characters(ToolHostHello, "machine_name")] or "unknown"
        self._number = 0
        """Of the last `hello` or heartbeat. It never goes back, on any connection."""
        self._last_registration = 0
        self._registrations: dict[int, Registration] = {}
        self._sets: dict[tuple[str, str], str] = {}
        """The name that Duale AI gave to each set of functions: a registration then sends the name alone."""
        self._calls: dict[tuple[str, int], Call] = {}
        """From the offer of each call to the end of its function and its receipt."""
        self._waiting: deque[Call] = deque()
        # The calls that take a slot, and those of them whose function runs. Not counted from `_calls` at each message:
        # the work of many calls at once would grow with the square of their number. Only `_end_call()` takes one out,
        # and nothing enforces that: a call that ended elsewhere would keep its slot for ever.
        self._taken: set[Call] = set()
        self._running: set[Call] = set()
        self._is_stopping = False
        self._is_left = False
        """No client can register any more."""
        self._open_circuits: set[tuple[str, str]] = set()
        """The functions that Duale AI gives a rest, by Agent and name: the log has one line for each rest."""

        self._connector: HostConnector
        self._link: Link | None = None
        self._try: asyncio.Timeout | None = None
        """The limit of `_while_needed()`, while something waits in it."""
        self._unused_timer: asyncio.TimerHandle | None = None
        self._failures = 0
        """The failed tries in a row, since Duale AI last accepted a registration."""
        self._trouble: DualeAIError | None = None
        """Why the last try failed."""
        self._down_since: float | None = None
        self._is_outage_told = False

        self._arrived = asyncio.Event()
        """A registration came, or none can come any more."""
        self._changed = asyncio.Event()
        """Something ended: whoever waits for it looks again."""
        self._slots_are_due = False
        self._known: set[Registration] = set()
        """Those that are not over: some end while Duale AI knows them no more."""
        self._jobs: asyncio.TaskGroup

        log.writer.join()
        self._writer = log.writer
        """For the log lines of the thread: Duale AI would take a host that waits for a log handler for a dead one."""
        self._is_up: Future[None] = Future()
        self._is_over: Future[None] = Future()
        """The thread sets it last: it has left its connection and the writer of the log. `close()` waits for it."""
        self._begin()

    def _begin(self) -> None:
        """Start the thread. Raises when it ends before anybody can register: nobody then keeps an exchange that is
        dead."""
        thread = threading.Thread(target=self._live, name="dualeai: exchange", daemon=True)
        _spare_from_debugger(thread)
        try:
            thread.start()
        except RuntimeError:
            # The system refuses one more thread.
            self._loop.close()
            self._writer.leave()
            raise
        self._is_up.result()

    # What the functions' side asks, from any thread

    def register(self, registration: Registration) -> None:
        """Offer functions. `registration.accepted` and `registration.over` say what comes of it."""
        # 1,024 bytes are more than the rest of the message takes.
        if registration.size + 1024 > MOST_BYTES:
            raise ConfigurationError(
                f"These functions take {registration.size:,} bytes, and Duale AI takes at most {MOST_BYTES:,}: "
                "shorten their descriptions and their inputs, or declare fewer functions."
            )
        try:
            self._loop.call_soon_threadsafe(self._add, registration)
        except RuntimeError:
            raise _thread_error() from None

    def finish(self, registration: Registration, patience: timedelta, *, host_stops: bool) -> None:
        """End a registration. Its functions have `patience`, then the calls that still run go back to Duale AI.

        `registration.over` says when. `host_stops` is for the log, and also ends a connection that nothing else uses:
        the end of one Task stops no host.
        """
        if not registration.over.done():
            self._post(self._start, partial(self._finish, registration, patience, host_stops=host_stops))

    def stop(self) -> None:
        """End every registration of this host, whose process ends. A signal can call it at any moment."""
        self._post(self._start, self._stop)

    def end(self) -> Future[None]:
        """End the thread, once nothing is registered. The result comes when the thread ends.

        It comes at once when functions are still registered, which then keep the thread: those of a client that went
        without `close()`, while its Task runs.
        """
        ended: Future[None] = Future()
        # The one that waits can give up, and this goes on.
        ended.set_running_or_notify_cancel()

        def tell(_: object) -> None:
            if not ended.done():
                ended.set_result(None)

        def left() -> None:
            self._is_left = True
            self._arrived.set()
            self._end_unused_link()
            if self._registrations:
                tell(None)

        self._post(left)
        self._is_over.add_done_callback(tell)
        return ended

    def say_the_rest(self) -> Future[None]:
        """Send what still waits, such as a result, before the process ends. When nothing does, it says no goodbye:
        every script would wait for the answer."""

        # TODO: when a cancelled `ask()` still holds its functions, no goodbye leaves here, and Duale AI finds the end
        # of this host by its silence, as after a crash.
        def waits() -> bool:
            is_queued = self._link is not None and self._link.has_more
            return is_queued or any(call.message for call in self._calls.values())

        said: Future[None] = Future()

        async def say() -> None:
            try:
                if waits():
                    self._end_unused_link()
                    await self._until(lambda: not waits() and not self._is_leaving(), _SOON)
            finally:
                said.set_result(None)

        try:
            self._loop.call_soon_threadsafe(self._start, say)
        except RuntimeError:
            # The thread ended by itself.
            said.set_result(None)
        return said

    def pause(self) -> threading.Event:
        """Hold the thread at a known place until the event is set."""
        here, go = threading.Event(), threading.Event()

        def hold() -> None:
            here.set()
            go.wait()

        self._post(hold)
        # It can be busy, or be the one that asks.
        here.wait(_SOON.total_seconds())
        return go

    def _post(self, work: Callable[..., object], *given: object) -> None:
        """Have the thread do something, unless it has ended: nobody needs it then."""
        with suppress(RuntimeError):
            self._loop.call_soon_threadsafe(work, *given)

    # The thread

    def _live(self) -> None:
        """Do the whole work of the thread."""
        log.write_beside()
        try:
            self._runner.run(self._main(), context=contextvars.Context())
        except BaseException as error:  # noqa: BLE001 -- nobody else would hear of it
            log.error("The thread that hosts your functions ended by itself.", exc_info=error)
        finally:
            self._clean()

    def _clean(self) -> None:
        """Leave nothing that depends on this thread. After a fault, another one can start."""
        for key, exchange in list(_EXCHANGES.items()):
            if exchange is self:
                _EXCHANGES.pop(key, None)
        if not self._is_up.done():
            self._is_up.set_exception(_thread_error())
        # What ended the thread, such as a `SystemExit`, can come out of it again.
        with suppress(BaseException):
            self._runner.close()
        # Whoever hears of the end, below, can end the process, or start a host at once: the last lines are out by then,
        # and the writer no longer counts this thread.
        with suppress(TimeoutError):
            self._writer.leave().result(_SOON.total_seconds())
        self._settle(list(self._known), _thread_error())
        self._is_over.set_result(None)

    async def _main(self) -> None:
        # NOTE: asyncio logs a lookup that fails after its connection was given up, as an error that nobody heard.
        self._loop.set_default_executor(_Threads())
        # The tries share one exchange. One whose answer got lost ends during the second try, and the third asks again.
        patience = replace(CREDENTIAL_TIMING, exchange=1.5 * self._timing.open)
        credentials = Credentials(self._endpoint, self._token, patience)
        self._connector = HostConnector(self._endpoint, credentials, self._roots)
        try:
            # A fault in any part of it ends the whole.
            async with asyncio.TaskGroup() as self._jobs:
                self._is_up.set_result(None)
                while self._registrations or self._link is not None or not self._is_left:
                    await self._connect()
        finally:
            # Duale AI then offers at once, to another host, the calls that this one did not confirm.
            if self._link is not None:
                await self._link.close()
            await self._connector.close()

    def _start(self, work: Callable[[], Coroutine[object, object, None]]) -> None:
        """Do something beside the rest, unless the thread is ending: `_clean` then ends every registration, and whoever
        waits for a goodbye has a limit."""
        job = work()
        try:
            self._jobs.create_task(job, name="dualeai: ending functions")
        except RuntimeError:
            job.close()

    # The connection

    async def _connect(self) -> None:
        """Open a connection, use it until another one is needed, then wait as long as this asks for."""
        if not self._registrations:
            await self._rest_unused()
            return
        began = time.monotonic()
        is_late = self._failures + 1 >= _SAID_AFTER
        try:
            async with self._while_needed():
                connection = await self._connector.open(
                    self._timing.open,
                    for_the_socket=self._timing.open_late if is_late else self._timing.open,
                )
        except TimeoutError:
            # Nobody needs it any more. An opening that takes too long raises a `DualeAIError`.
            return
        except DualeAIError as error:
            await self._fail(self._named(error), began)
            return
        if self._link is not None:
            # It worked until now.
            await self._link.close()
        if not self._registrations:
            await connection.close()
            return
        # Nothing waits between the end of the earlier connection and `hello`, so that its number and its calls are
        # true.
        link = self._link = Link(connection, self._timing, next_beat=self._next_beat, hear=self._hear)
        self._greet(link)
        why = await link.over
        if not isinstance(why, DualeAIError) and why is not Ending.CUT:
            return
        self._link = None
        self._changed.set()
        # Beside the rest: often, nothing answers its goodbye any more.
        self._jobs.create_task(link.close(), name="dualeai: closing a connection")
        if why is Ending.CUT and not link.is_answered:
            why = unreachable(self._endpoint, "the connection was cut before an answer")
        if isinstance(why, DualeAIError):
            await self._fail(why, time.monotonic())
        else:
            self._down_since = self._down_since or time.monotonic()
            await self._rest()

    @asynccontextmanager
    async def _while_needed(self) -> AsyncGenerator[None, None]:
        """Let something wait, until nobody needs this host: `_end_unused_link()` then has it raise a `TimeoutError`."""
        try:
            async with asyncio.timeout(None) as self._try:
                yield
        finally:
            self._try = None

    async def _rest_unused(self) -> None:
        """Close what nothing needs, and wait for a registration."""
        if self._link is not None:
            await self._link.close()
            self._link = None
            self._changed.set()
        self._works()
        while not self._registrations and not self._is_left:
            self._arrived.clear()
            await self._arrived.wait()

    async def _rest(self) -> None:
        """Wait before a connection in place of one that was cut. A registration that comes meanwhile does not wait."""
        is_waited = self._is_busy() or any(call.message for call in self._calls.values())
        least, most = self._timing.back_busy if is_waited else self._timing.back_idle
        self._arrived.clear()
        with suppress(TimeoutError):
            async with asyncio.timeout(random.uniform(least.total_seconds(), most.total_seconds())):
                await self._arrived.wait()

    async def _fail(self, error: DualeAIError, began: float) -> None:
        """End the registrations that a refusal concerns, then wait before the next try."""
        for registration in list(self._registrations.values()):
            if _ends(error, registration):
                self._refuse(registration, error)
        if not self._registrations:
            return
        self._failures += 1
        self._trouble = error
        self._down_since = self._down_since or began
        self._tell_outage(error)
        tries, spread = self._timing.tries, self._timing.spread
        wait = tries[min(self._failures, len(tries)) - 1]
        if self._failures >= _SAID_AFTER:
            wait += spread * random.random()
        details = error.problem_details
        if details is not None and details.retry_after_seconds is not None:
            wait = max(wait, timedelta(seconds=details.retry_after_seconds))
        # Never longer: Duale AI gives the calls of a host that is quiet for 10 seconds to another.
        wait = min(wait, tries[-1] + spread)
        with suppress(TimeoutError):
            async with self._while_needed():
                await asyncio.sleep(began + wait.total_seconds() - time.monotonic())

    def _tell_outage(self, error: DualeAIError) -> None:
        """Write one line for one outage: at once when this host never worked, else when it lasts."""
        # Duale AI gives a name only to functions that it accepted.
        if self._is_outage_told or self._failures < (_SAID_AFTER if self._sets else 1):
            return
        if self._connector.is_unsure:
            # The next try says it.
            return
        self._is_outage_told = True
        log.warning("%s Trying again.", error, extra={"trace_id": error.trace_id})

    def _works(self) -> None:
        """Forget the failures: Duale AI accepted a registration, or nobody needs an answer."""
        if self._is_outage_told and self._down_since is not None and self._registrations:
            log.info("Duale AI answers again, after %.0f s.", time.monotonic() - self._down_since)
        self._failures, self._trouble, self._down_since, self._is_outage_told = 0, None, None, False

    # What this host says

    def _greet(self, link: Link) -> None:
        """Say `hello`, then all that Duale AI must hear again."""
        for call in list(self._calls.values()):
            if call.state is State.OFFERED:
                # An offer dies with its connection: `hello` does not name it, so Duale AI offers the call again.
                self._end_call(call)
        self._number += 1
        hello = ToolHostHello.model_construct(
            type="hello",
            process_id=self._process_id,
            machine_name=self._machine_name,
            number=self._number,
            registrations=[],
            runs=self._runs(),
        )
        size, later = len(wire_bytes(hello)), []
        for registration in self._registrations.values():
            one = self._written_for(registration, link)
            size += len(wire_bytes(one)) + 1
            # One that Duale AI accepted would be over without its name here. The others follow, at the pace of a large
            # message.
            if registration.accepted.done() or size <= PIECE_BYTES:
                hello.registrations.append(one)
            else:
                later.append(registration)
        link.start(hello, self._jobs)
        link.plan(is_busy=self._is_busy())
        self._tell_slots()
        for registration in later:
            self._declare(link, registration)
        for call in self._calls.values():
            self._send(call)

    def _written_for(self, registration: Registration, link: Link) -> ToolRegistration:
        """Write a registration, with its functions whole until Duale AI gives their name."""
        key = self._set_of(registration, link)
        tools_id = None if key in link.unnamed else self._sets.get(key)
        if tools_id is None:
            link.unnamed.add(key)
        # Checked already. A field that is `None` is left out of the message.
        return ToolRegistration.model_construct(
            registration=registration.number,
            agent_id=registration.agent_id or link.service_account_id,
            task_id=registration.task_id,
            tools_id=tools_id,
            tools=registration.published if tools_id is None else None,
        )

    @staticmethod
    def _set_of(registration: Registration, link: Link) -> tuple[str, str]:
        """Name a set of functions here: Duale AI gives the same functions another name for another Agent."""
        return registration.agent_id or link.service_account_id, registration.fingerprint

    def _declare(self, link: Link, registration: Registration) -> None:
        def written() -> ToolHostRegister:
            registrations = [self._written_for(registration, link)]
            return ToolHostRegister.model_construct(type="register", registrations=registrations)

        if self._set_of(registration, link) in link.unnamed:
            # In turn: the same functions, whole for many Tasks at once, would hold the heartbeats back. By then, they
            # can have their name.
            link.send(lambda: wire_bytes(written()))
        else:
            link.say(written())

    def _send(self, call: Call) -> None:
        """Send how a call ended, if it did: once on each connection, until its receipt."""

        def leaves() -> bytes | None:
            call.has_left = call.message is not None
            return call.message

        if call.message is not None and self._link is not None:
            self._link.send(leaves)

    def _runs(self) -> list[ToolRun]:
        return [
            ToolRun(tool_call_id=call.offer.tool_call_id, run=call.offer.run)
            for call in self._calls.values()
            if call.named
        ]

    def _is_busy(self) -> bool:
        """Tell whether this host has a call, or functions that Duale AI has not accepted yet."""
        return any(call.named for call in self._calls.values()) or any(
            not one.accepted.done() for one in self._registrations.values()
        )

    def _next_beat(self, link: Link) -> Beat:
        """Write a heartbeat, and ask each event loop whether it still answers."""
        self._number += 1
        for registration in list(self._registrations.values()):
            self._ask(registration, lambda: None)
        message = wire_bytes(ToolHostHeartbeat(type="heartbeat", number=self._number, runs=self._runs()))
        waiting = len(message) + sum(len(call.message) for call in self._calls.values() if call.message is not None)
        # Those that travel whole, until Duale AI gives their names.
        waiting += sum(one.size for one in self._registrations.values() if self._set_of(one, link) in link.unnamed)
        return Beat(self._number, message, is_busy=self._is_busy(), is_behind=waiting > PIECE_BYTES)

    # Free slots

    def _tell_slots(self) -> None:
        """Say how many calls can start, once for all that changes now."""
        if not self._slots_are_due:
            self._slots_are_due = True
            self._loop.call_soon(self._tell_slots_now)

    def _tell_slots_now(self) -> None:
        self._slots_are_due = False
        link = self._link
        if link is None or not link.is_open:
            return
        slots = (link.received + self._free(), self._is_stopping)
        if slots != link.slots:
            link.slots = slots
            link.say(ToolHostSlots(type="slots", offers_allowed=slots[0], stopping=slots[1]))

    def _free(self) -> int:
        """Count the free slots for the calls of `serve_tools()`. The calls that wait for one here come first."""
        is_mute = any(one.mute for one in self._registrations.values())
        if self._is_stopping or is_mute:
            return 0
        return max(0, self._most_at_once() - len(self._taken))

    def _most_at_once(self) -> int:
        return min((one.most_at_once for one in self._registrations.values()), default=0)

    def _ask(self, registration: Registration, then: Callable[[], None]) -> None:
        """Have the event loop of the functions answer, then go on.

        When the one of a `serve_tools()` does not answer, this host is offered no new call, except those of an `ask()`:
        the call would only wait.
        """
        if registration.turn is None and registration.task_id is None:
            registration.turn = self._loop.call_later(self._timing.mute.total_seconds(), self._silence, registration)
        if not registration.do(self._post, partial(self._hear_turn, registration, then)):
            # Its event loop ended without `close()`.
            self._loop.call_soon(self._end, registration, None)

    def _silence(self, registration: Registration) -> None:
        registration.turn = None
        if not registration.mute:
            log.warning(
                "The event loop of serve_tools() does not answer: this host gets no new call until it does. An async "
                "def function without an await can hold it."
            )
        registration.mute = True
        self._tell_slots()

    def _hear_turn(self, registration: Registration, then: Callable[[], None]) -> None:
        if registration.turn is not None:
            registration.turn.cancel()
            registration.turn = None
        if registration.mute:
            registration.mute = False
            self._tell_slots()
        then()

    # Registrations

    def _add(self, registration: Registration) -> None:
        self._known.add(registration)
        if self._is_stopping:
            self._settle([registration], None)
            return
        self._last_registration += 1
        registration.number = self._last_registration
        registration.acceptance = self._loop.call_later(
            self._timing.accept.total_seconds(), self._give_up, registration
        )
        self._registrations[registration.number] = registration
        self._arrived.set()
        self._tell_slots()
        if self._link is not None and not self._link.over.done():
            self._declare(self._link, registration)
            # A connection that waited can be dead, and nobody knows: after a rest, the heartbeat that this asks for
            # leaves at once, and without an answer, another connection soon takes the place of this one.
            self._link.plan(is_busy=True)

    def _give_up(self, registration: Registration) -> None:
        """End a registration that Duale AI did not accept in time."""
        why = f"no answer in {limit(self._timing.accept.total_seconds())}"
        self._end(registration, self._trouble or unreachable(self._endpoint, why))
        # The next one must not wait on a connection that gives no answer.
        self._end_unused_link()

    def _refuse(self, registration: Registration, error: DualeAIError) -> None:
        """End a registration that no new try repairs. The functions of an accepted one have a moment to end."""
        if not registration.accepted.done():
            # Whoever waits for it raises the error.
            self._end(registration, error)
            return
        registration.variables.copy().run(log.error, "%s", error, extra={"trace_id": error.trace_id})
        for call in self._calls_of([registration]):
            if call.has_value:
                self._tell_refused(call, LOST)
        registration.refusal = error
        self._remove(registration)
        self._start(partial(self._let_go, registration, error))

    async def _let_go(self, registration: Registration, error: DualeAIError) -> None:
        """Give the functions of a lost registration a moment to end: nothing of them counts any more."""
        self._hurry([registration], self._timing.stop)
        running = [call for call in self._calls_of([registration]) if call.state is State.RUNNING]
        await self._until(lambda: all(call.state is State.ENDED for call in running), self._timing.stop)
        for call in running:
            self._abort(call)
        await self._last_words()
        self._settle([registration], error)

    def _end(self, registration: Registration, error: DualeAIError | None) -> None:
        self._remove(registration)
        self._settle([registration], error)

    def _settle(self, registrations: Iterable[Registration], error: DualeAIError | None) -> None:
        """Say that registrations are over, once."""
        for registration in registrations:
            if registration in self._known:
                self._known.discard(registration)
                registration.over.set_result(error)
                if not registration.accepted.done():
                    registration.accepted.set_result(None)

    def _remove(self, registration: Registration) -> None:
        """Take a registration out, with its calls. A function that still runs keeps its slot."""
        if self._registrations.pop(registration.number, None) is None:
            return
        for timer in (registration.acceptance, registration.turn):
            if timer is not None:
                timer.cancel()
        for call in self._calls_of([registration]):
            if call.stopped in (None, ToolRunEndReason.moved):
                call.stopped = LOST
            call.named, call.message, call.has_value = False, None, False
            if call.state is not State.RUNNING or registration.context.loop.is_closed():
                self._end_call(call)
        if self._link is not None and not registration.forgotten:
            gone = ToolHostUnregister(type="unregister", registration=registration.number)
            # In turn: a `register` can still wait there, and would come after this.
            self._link.send(lambda: wire_bytes(gone))
        if not self._registrations:
            if self._unused_timer is not None:
                self._unused_timer.cancel()
            # Once every client left, nobody can use it again.
            linger = timedelta(0) if self._is_left else self._timing.linger
            self._unused_timer = self._loop.call_later(linger.total_seconds(), self._end_unused_link)
        self._fill()
        self._tell_slots()

    def _end_unused_link(self) -> None:
        """End the connection, unless something is registered. Once every client left, also end what waits for one."""
        if self._registrations:
            return
        if self._link is not None:
            self._link.say_what_waits()
            self._link.end(Ending.UNUSED)
        # Before, the next registration can use the connection that opens.
        if self._is_left and self._try is not None and not self._try.expired():
            self._try.reschedule(self._loop.time())

    # The end

    async def _finish(self, registration: Registration, patience: timedelta, *, host_stops: bool) -> None:
        await self._wind_down([registration], patience, host_stops=host_stops)
        await self._last_words()
        self._settle([registration], None)

    async def _stop(self) -> None:
        if self._is_stopping:
            return
        own = list(self._registrations.values())
        self._is_stopping = True
        self._tell_slots()
        count = len(self._waited(own))
        calls = "1 call still runs" if count == 1 else f"{count} calls still run"
        most = limit(self._timing.stop.total_seconds())
        log.info("Stopping: %s.", f"{calls}, {most} at most" if count else "no call runs")
        await self._wind_down(own, self._timing.stop, host_stops=True)
        log.info("Stopped.")
        await self._last_words()
        self._is_stopping = False
        self._settle(own, None)
        for registration in own:
            # Otherwise a call that waits for the end of a Task would hold the process.
            registration.do(registration.context.interrupt)

    async def _wind_down(self, registrations: list[Registration], patience: timedelta, *, host_stops: bool) -> None:
        """Take no new call, let the functions end, give the other calls back, then leave."""
        for registration in registrations:
            registration.closing = True
        self._hurry(registrations, patience)
        await self._until(lambda: not self._waited(registrations), patience)
        for call in self._waited(registrations):
            # Given back first, then cancelled: the other way round, the model could read what a function raises when it
            # is cancelled.
            self._give_back(call)
            if call.state is State.RUNNING:
                if host_stops:
                    call.lines.stopping()
                self._abort(call)
        await self._until(
            lambda: all(call.message is None for call in self._calls_of(registrations)), self._timing.receipts
        )
        for call in self._calls_of(registrations):
            if call.has_value:
                call.lines.without_receipt(call.seconds)
        for registration in registrations:
            self._remove(registration)
        if host_stops:
            self._end_unused_link()

    async def _last_words(self) -> None:
        """Let the log and the goodbye leave: the process can end as soon as the functions' side hears of the end.

        Duale AI then hears of it now, and not by a silence. Neither holds the process for long.
        """
        written = self._writer.written()
        written.add_done_callback(lambda _: self._post(self._changed.set))
        await self._until(lambda: written.done() and not self._is_leaving(), _SOON)

    def _is_leaving(self) -> bool:
        return self._link is not None and self._link.over.done() and not self._registrations

    def _hurry(self, registrations: list[Registration], patience: timedelta) -> None:
        """Have the functions read the time that they have left."""
        for registration in registrations:
            registration.leaves_at = time.monotonic() + patience.total_seconds()
        for call in self._calls_of(registrations):
            if call.context is not None:
                end_within(call.context, patience)

    async def _until(self, is_so: Callable[[], bool], patience: timedelta) -> None:
        """Wait until something is so, for `patience` at most."""
        with suppress(TimeoutError):
            async with asyncio.timeout(patience.total_seconds()):
                while not is_so():
                    self._changed.clear()
                    await self._changed.wait()

    def _calls_of(self, registrations: list[Registration]) -> list[Call]:
        return [call for call in self._calls.values() if call.registration in registrations]

    def _waited(self, registrations: list[Registration]) -> list[Call]:
        return [call for call in self._calls_of(registrations) if call.is_waited]

    # What Duale AI says

    def _hear(self, link: Link, message: str | bytes) -> None:
        try:
            kind = read_wire_model(_Instruction, message, "a message").type
            model = _INSTRUCTIONS.get(kind)
            if model is None:
                # A message of a later version.
                return
            instruction = read_wire_model(model, message, f'"{kind}"')
        except DualeAIError as error:
            log.error("%s", error)
            return
        match instruction:
            case ToolHostRegistered():
                self._hear_registered(link, instruction)
            case ToolHostOffer():
                self._hear_offer(link, instruction)
            case ToolHostStart():
                self._hear_start(instruction)
            case ToolHostStop():
                self._hear_stop(instruction)
            case ToolHostReceipt():
                self._hear_receipt(instruction)
            case ToolHostHeartbeatAnswer():
                link.answered(instruction.number)
                self._hear_circuits(instruction)
            case ToolHostHeartbeatRequest():
                link.beat()
            case ToolHostClosed():
                self._hear_closed(link, instruction)

    def _hear_registered(self, link: Link, message: ToolHostRegistered) -> None:
        link.is_answered = True
        registration = self._registrations.get(message.registration)
        if registration is None:
            return
        key = self._set_of(registration, link)
        if message.tools_id is None:
            # Duale AI does not know the name of this set: it asks for the functions themselves. The next connection
            # says the name again: `hello` would hold the functions once for each Task.
            link.unnamed.add(key)
            self._declare(link, registration)
            return
        link.unnamed.discard(key)
        self._sets[key] = message.tools_id
        if registration.acceptance is not None:
            registration.acceptance.cancel()
        if not registration.accepted.done():
            registration.shared_most = self._most_at_once()
            registration.accepted.set_result(registration.agent_id or link.service_account_id)
        self._works()

    def _hear_closed(self, link: Link, message: ToolHostClosed) -> None:
        problem = message.problem
        if message.registration is None:
            # Without a problem, this connection still works until the next one is open.
            why = Ending.REPLACED if problem is None else self._named(answer_error(problem.status, problem))
            link.end(why)
        elif (registration := self._registrations.get(message.registration)) is not None:
            registration.forgotten = link is self._link
            if problem is None:
                registration.task_ended = True
                for call in self._waited([registration]):
                    self._stop_run(call, ToolRunEndReason.task_ended)
                # The receipt of a result that left before a cut can come behind this message.
                self._start(partial(self._finish, registration, timedelta(0), host_stops=False))
            else:
                self._refuse(registration, self._refusal(link, registration, problem))

    def _refusal(self, link: Link, registration: Registration, problem: ProblemDetails) -> DualeAIError:
        """Say why Duale AI refuses functions, in the names that the customer gave."""
        for one in problem.errors or ():
            one.field = _place_of(one.field, registration)
        error = self._named(answer_error(problem.status, problem))
        if problem.status == HTTPStatus.FORBIDDEN:
            last_four = self._token.get_secret_value()[-4:]
            agent_id = registration.agent_id or link.service_account_id
            error.args = (
                f"The token that ends in {last_four} may not host Tools for Agent {agent_id}: it needs "
                f"agent:register_tools. {CHECK_THE_AGENT}",
            )
        return error

    def _named(self, error: DualeAIError) -> DualeAIError:
        """Name the token that Duale AI refuses, for whoever reads the log of a host: by its last characters alone."""
        details = error.problem_details
        if details is not None and details.status == HTTPStatus.UNAUTHORIZED:
            error.args = (
                f"Duale AI at {self._endpoint} refuses the token that ends in {self._token.get_secret_value()[-4:]}: "
                "it was cut, has ended, was revoked, or belongs to a deleted account or another environment.",
            )
        return error

    def _hear_circuits(self, message: ToolHostHeartbeatAnswer) -> None:
        """Say once that Duale AI gives a function a rest on this host."""
        now = set()
        for one in message.open_circuits:
            now.add((one.agent_id, one.tool_name))
            if (one.agent_id, one.tool_name) not in self._open_circuits:
                log.warning(
                    '"%s" gets no call for %d s on this host: several runs in a row gave no result.',
                    one.tool_name,
                    math.ceil(one.remaining_ms / 1000),
                )
        self._open_circuits = now

    # The calls

    def _hear_offer(self, link: Link, offer: ToolHostOffer) -> None:
        registration = self._registrations.get(offer.registration)
        link.received += 1
        is_taken = (
            registration is not None
            and not registration.closing
            and offer.tool_name in registration.tools
            # One for a Task alone comes even without a free slot, and waits here for one: often, no other host can
            # take it.
            and (registration.task_id is not None or self._free() > 0)
        )
        self._tell_slots()
        if registration is None or not is_taken:
            # Once, on this connection alone: without an answer, another host gets it.
            link.say(_given_back(offer, may_have_acted=False))
            return
        call = Call(offer, registration)
        self._calls[call.key] = call
        self._taken.add(call)
        self._ask(registration, partial(self._confirm, link, call))

    def _confirm(self, link: Link, call: Call) -> None:
        """Say that the function of an offer is ready to start."""
        if call.state is not State.OFFERED:
            return
        if not link.is_open:
            self._end_call(call)
            return
        call.state, call.named = State.CONFIRMED, True
        link.say(ToolHostConfirm(type="confirm", tool_call_id=call.offer.tool_call_id, run=call.offer.run))
        link.plan(is_busy=True)

    def _hear_start(self, message: ToolHostStart) -> None:
        """Start a function: Duale AI stored the confirmation, so no other host has the call."""
        call = self._calls.get((message.tool_call_id, message.run))
        # Said again on another connection, it changes nothing.
        if call is None or call.state is not State.CONFIRMED:
            return
        if call.registration.closing:
            self._give_back(call)
            return
        call.state = State.WAITING
        call.timer = self._loop.call_later(max(0.0, call.ends_at - time.monotonic()), self._pass, call)
        self._waiting.append(call)
        self._fill()

    def _fill(self) -> None:
        """Start the calls that wait, in their order, while a slot is free."""
        while self._waiting and len(self._running) < self._most_at_once():
            call = self._waiting.popleft()
            # The timer ends the one whose time limit has passed, also when `start` came that late.
            is_registered = call.registration.number in self._registrations
            if call.state is State.WAITING and is_registered and time.monotonic() < call.ends_at:
                self._run(call)

    def _run(self, call: Call) -> None:
        offer, registration = call.offer, call.registration
        call.state = State.RUNNING
        self._running.add(call)
        if offer.run > 1:
            call.lines.again(offer.run)
        call.context = context = ToolContext(
            task_id=offer.task_id,
            tool_call_id=offer.tool_call_id,
            # Counted from the offer: the wait in this process is a part of it.
            timeout=timedelta(seconds=max(0.0, min(call.ends_at, registration.leaves_at) - time.monotonic())),
            started_by=TaskParticipant(id=offer.started_by.id),
            corrected_by=tuple(TaskParticipant(id=one.id) for one in offer.corrected_by),
        )
        registration.do(call.start, context, partial(self._report, call))

    def _report(self, call: Call, outcome: Outcome) -> None:
        self._post(self._hear_outcome, call, outcome)

    def _abort(self, call: Call) -> None:
        call.registration.do(call.abort)

    def _pass(self, call: Call) -> None:
        """Do what the time limit of a call asks for. Nothing leaves: Duale AI ends the call by itself."""
        if call.timer is not None:
            call.timer.cancel()
            call.timer = None
        if call.state is State.WAITING:
            running = len(self._running)
            call.lines.never_started(call.limit, None if running < self._most_at_once() else running)
            self._end_call(call)
        elif call.state is State.RUNNING and not call.given_up:
            # One that was stopped before says at its end why it counts for nothing.
            call.given_up = call.stopped is None
            self._abort(call)
            # Most functions end at once: the line then says so.
            call.timer = self._loop.call_later(self._timing.mute.total_seconds(), self._tell_late, call)
            self._changed.set()

    def _tell_late(self, call: Call) -> None:
        call.timer = None
        # Its Task can be over, and nothing else registered.
        slots = self._most_at_once() or call.registration.most_at_once
        call.lines.late(call.limit, None if call.state is State.ENDED else slots)

    def _hear_outcome(self, call: Call, outcome: Outcome) -> None:
        """Hear how a function ended, and decide what of it leaves."""
        call.seconds = outcome.seconds
        is_value = isinstance(outcome.result, ToolRunSuccess)
        if call.given_up:
            if call.timer is not None:
                call.timer.cancel()
                call.state = State.ENDED
                self._tell_late(call)
            if outcome.error is not None:
                call.lines.after(outcome.error)
        elif call.stopped is not None and not (call.stopped == ToolRunEndReason.moved and is_value):
            call.lines.for_nothing(call.seconds, call.stopped)
        else:
            # After "moved", a value still counts when it comes before the one of the other host. An error is not sent:
            # that host can still answer.
            call.message, call.has_value = outcome.message, is_value
            self._send(call)
            # For a value, the receipt says whether it counted.
            call.lines.without_value(outcome)
        self._end_call(call)

    def _give_back(self, call: Call) -> None:
        """Release a call, which another host then gets. Its function can go on, and nothing of it counts."""
        if call.state is State.OFFERED:
            if self._link is not None:
                self._link.say(_given_back(call.offer, may_have_acted=False))
            self._end_call(call)
            return
        call.message = wire_bytes(_given_back(call.offer, may_have_acted=call.state is State.RUNNING))
        self._send(call)
        if call.state is State.RUNNING:
            call.given_up = True
            if call.timer is not None:
                call.timer.cancel()
                call.timer = None
            self._changed.set()
        else:
            self._end_call(call)

    def _end_call(self, call: Call) -> None:
        """Free the slot of a call: its function ended, or never starts."""
        if call.timer is not None:
            call.timer.cancel()
            call.timer = None
        call.state = State.ENDED
        self._taken.discard(call)
        self._running.discard(call)
        self._forget(call)
        self._fill()
        self._tell_slots()

    def _forget(self, call: Call) -> None:
        if call.state is State.ENDED and not call.named and call.message is None:
            self._calls.pop(call.key, None)
        self._changed.set()

    def _hear_stop(self, message: ToolHostStop) -> None:
        call = self._calls.get((message.tool_call_id, message.run))
        # After "moved", a value still counts. After a lost registration, nothing does.
        if call is not None and call.stopped != LOST:
            self._stop_run(call, message.reason)

    def _stop_run(self, call: Call, reason: str) -> None:
        """Cancel a run that Duale AI no longer counts."""
        # Named again, it would bring the same message back.
        call.named = False
        if reason == ToolRunEndReason.time_limit and not call.given_up:
            # The clock of Duale AI came first.
            self._pass(call)
        call.stopped = str(reason)
        if not (reason == ToolRunEndReason.moved and call.has_value):
            if call.has_value:
                self._tell_refused(call, call.stopped)
            call.message, call.has_value = None, False
        if call.state is State.RUNNING:
            self._abort(call)
            self._forget(call)
        else:
            self._end_call(call)

    def _hear_receipt(self, message: ToolHostReceipt) -> None:
        call = self._calls.get((message.tool_call_id, message.run))
        if call is None:
            return
        if call.has_value and message.refused_because is None:
            call.lines.answered(call.seconds)
        elif call.has_value:
            self._tell_refused(call, str(message.refused_because))
        call.named, call.message, call.has_value = False, None, False
        self._forget(call)

    @staticmethod
    def _tell_refused(call: Call, why: str) -> None:
        """Say what became of a value. One that left can have counted before Duale AI lost sight of its run."""
        if call.has_left and why in (LOST, ToolRunEndReason.unknown):
            call.lines.without_receipt(call.seconds)
        else:
            call.lines.for_nothing(call.seconds, why)


class _Instruction(BaseModel):
    """What is read first of each message: a later version can send some that this one does not know."""

    type: str


_INSTRUCTIONS: Final[dict[str, type[BaseModel]]] = {
    get_args(model.model_fields["type"].annotation)[0]: model
    for model in get_args(get_args(ToolHostInstruction.__value__)[0])
}
"""The messages of Duale AI that this version knows, by name."""


def _ends(error: DualeAIError, registration: Registration) -> bool:
    """Tell whether a refusal of the whole connection ends a registration. Otherwise, it waits for the next one."""
    if isinstance(error, DualeAIAuthError | ConfigurationError):
        return True
    # What Duale AI once accepted was right: a clock is soon set, and the next try can pass.
    return isinstance(error, ClockError | BusinessError) and not registration.accepted.done()


def _given_back(offer: ToolHostOffer, *, may_have_acted: bool) -> ToolHostResult:
    release = ToolRunRelease(type="release", may_have_acted=may_have_acted)
    return ToolHostResult(type="result", tool_call_id=offer.tool_call_id, run=offer.run, result=release)


def _place_of(field: str | None, registration: Registration) -> str | None:
    """Write `registrations[0].tools[3].tool.parameters` as `"refund" parameters`: nobody counts functions."""
    found = re.search(r"\.tools\[(\d+)\]\.(?:tool\.)?(.+)$", field or "")
    if found is None or int(found[1]) >= len(registration.published):
        return field
    return f'"{registration.published[int(found[1])].tool.name}" {found[2]}'


def _thread_error() -> DualeAIError:
    return DualeAIError("The thread that hosts your functions ended by itself.")


def _spare_from_debugger(thread: threading.Thread) -> None:
    """Keep a thread out of a breakpoint, which stops every other one: this host would look dead for that time."""
    # The debuggers of the usual editors read this name.
    thread.pydev_do_not_trace = True  # ty: ignore[missing-attribute] -- theirs, not Python's


# A fork


_PAUSES: Final[list[Callable[[], None]]] = []
"""What lets each thread go on."""


def _before_fork() -> None:
    """Hold each thread at a known place while the process forks.

    Otherwise it can hold a lock, such as the one of `sys.stderr`, which nobody releases in the child: its first log
    line would wait for ever.
    """
    _TURN.acquire()
    # One that ends by itself leaves at any moment.
    _PAUSES.extend(exchange.pause().set for exchange in list(_EXCHANGES.values()))
    _PAUSES.append(log.writer.pause(_SOON))


def _after_in_parent() -> None:
    for go_on in _PAUSES:
        go_on()
    _PAUSES.clear()
    _TURN.release()


def _after_in_child() -> None:
    """Begin as another host: the thread did not come along, and the connection is the one of the parent."""
    _LEFT.extend(_EXCHANGES.values())
    _EXCHANGES.clear()
    log.writer = Writer()
    _PAUSES.clear()
    _TURN.release()


# Windows has no fork.
if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=_before_fork, after_in_parent=_after_in_parent, after_in_child=_after_in_child)
