"""One connection of a host: its heartbeats, its results, and what it was told of the free slots."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import Final

from pydantic import BaseModel

from dualeai._log import log
from dualeai._wire import wire_bytes
from dualeai.context import HostTiming
from dualeai.events.websocket import PIECE_BYTES, HostConnection, parts_of
from dualeai.exceptions import DualeAIError

_WINDOW_BYTES: Final = 4 * PIECE_BYTES
"""Bytes that leave in turn before the next piece waits for the answer to a heartbeat."""


class Ending(Enum):
    """Why a connection is over, when Duale AI gives no problem."""

    CUT = auto()
    REPLACED = auto()
    """Duale AI asks for another one. This one works until then."""
    UNUSED = auto()
    """No registration is left."""


@dataclass(frozen=True)
class Beat:
    """One heartbeat."""

    number: int
    message: bytes
    is_busy: bool
    """This host has a call, or functions that Duale AI has not accepted yet: the next heartbeat comes soon."""
    is_behind: bool
    """What leaves with it, or has no answer yet, can hold it back on a slow line: results, and functions."""


class Link:
    """One open connection. The exchange makes it, says `hello` on it, then waits for `over`."""

    def __init__(
        self,
        connection: HostConnection,
        timing: HostTiming,
        *,
        next_beat: Callable[["Link"], Beat],
        hear: Callable[["Link", str | bytes], None],
    ) -> None:
        self._connection = connection
        self._timing = timing
        self._next_beat = next_beat
        self._hear = hear
        self._loop = asyncio.get_running_loop()
        self.over: asyncio.Future[Ending | DualeAIError] = self._loop.create_future()
        self.is_open = True
        self.service_account_id: Final = connection.service_account_id
        self.is_answered = False
        """Duale AI answered a registration on it."""
        self.received = 0
        """The offers that came by it."""
        self.unnamed: set[tuple[str, str]] = set()
        """The sets of functions that travel whole on it, until Duale AI gives their names."""
        self.slots: tuple[int, bool] | None = None
        """What Duale AI was last told: all the offers that it can make on this connection, and whether this host stops.
        A total, so that an offer on its way is not counted twice."""
        self._turn: asyncio.Queue[Callable[[], bytes | None]] = asyncio.Queue()
        """The results, what is long, and what must not overtake it."""
        self._sending: asyncio.Task[None]
        self._beat_at = self._loop.time()
        self._beat_timer: asyncio.TimerHandle | None = None
        self._dead_timer: asyncio.TimerHandle | None = None
        """Runs from the first heartbeat after which nothing came."""
        self._breath: tuple[int, asyncio.Event] | None = None
        """The heartbeat whose answer the next piece waits for."""

    def start(self, hello: BaseModel, jobs: asyncio.TaskGroup) -> None:
        """Say the first message, then listen."""
        self._connection.say(wire_bytes(hello))
        jobs.create_task(self._listen(), name="dualeai: hearing Duale AI")
        self._sending = jobs.create_task(self._send_in_turn(), name="dualeai: sending results")

    def end(self, why: Ending | DualeAIError) -> None:
        """Say why this connection is over. Only `REPLACED` leaves it open until the next one."""
        if why is not Ending.REPLACED:
            self.is_open = False
            self._stop_timers()
        if not self.over.done():
            self.over.set_result(why)

    async def close(self) -> None:
        """Say goodbye, which ends the reading too. A result whose turn has not come leaves by the next connection."""
        self.end(Ending.UNUSED)
        self._sending.cancel()
        await self._connection.close()

    # What this host says

    def say(self, message: BaseModel) -> None:
        """Send one message at once, or in turn when it is long: the pieces of two messages must never mix."""
        data = wire_bytes(message)
        self._say(data, lambda: data)

    def _say(self, message: bytes, in_turn: Callable[[], bytes]) -> None:
        if len(message) > PIECE_BYTES:
            self.send(in_turn)
        elif self.is_open:
            self._connection.say(message)

    def send(self, still: Callable[[], bytes | None]) -> None:
        """Send a message in its turn. `still` gives it then, or `None` when it no longer counts."""
        if self.is_open:
            self._turn.put_nowait(still)

    @property
    def has_more(self) -> bool:
        """Something still waits for its turn."""
        return not self._turn.empty()

    def say_what_waits(self) -> None:
        """Send at once what still waits, such as that functions left. Nothing long is needed any more, and its pieces
        would mix with those of a message that was leaving."""
        while self.has_more:
            message = self._turn.get_nowait()()
            if message is not None and len(message) <= PIECE_BYTES:
                self._connection.say(message)

    async def _send_in_turn(self) -> None:
        """Send one message at a time.

        A heartbeat goes after every few pieces, and the next ones wait for its answer. Otherwise every sign of life
        would wait behind all the results, and a healthy host on a slow line would look dead.
        """
        ahead = 0
        while True:
            message = (await self._turn.get())()
            if message is None:
                continue
            for part in parts_of(message):
                self._connection.say_part(part)
                before, ahead = ahead, ahead + (len(part) if isinstance(part, bytes) else len(message))
                if ahead >= _WINDOW_BYTES:
                    ahead = 0
                    await self._breathe()
                elif before < _WINDOW_BYTES // 2 <= ahead:
                    # Its answer comes while the rest leaves: on a slow line, the whole takes longer than a connection
                    # that brings nothing has.
                    beat = self._short_beat()
                    if beat is not None:
                        self._send_beat(beat)

    def _short_beat(self) -> Beat | None:
        """Write a heartbeat that goes between two pieces. `None` with the names of many calls: it would only come after
        this message, and the timer sends the next one."""
        beat = self._next_beat(self)
        # The pieces before it can hold it back, even when nobody waits for their message any more.
        return replace(beat, is_behind=True) if len(beat.message) <= PIECE_BYTES else None

    async def _breathe(self) -> None:
        beat = self._short_beat()
        if beat is None:
            return
        passed = asyncio.Event()
        self._breath = (beat.number, passed)
        self._send_beat(beat)
        await passed.wait()

    # Heartbeats

    def plan(self, *, is_busy: bool) -> None:
        """Set the time of the next heartbeat."""
        if self._beat_timer is not None:
            self._beat_timer.cancel()
        if not self.is_open:
            return
        wait = self._timing.busy if is_busy else self._timing.idle
        self._beat_timer = self._loop.call_at(self._beat_at + wait.total_seconds(), self.beat)

    def beat(self) -> None:
        """Send a heartbeat."""
        self._send_beat(self._next_beat(self))

    def _send_beat(self, beat: Beat) -> None:
        self._beat_at = self._loop.time()
        # A long one is written again when its turn comes: its number never goes back, and a short one can leave before.
        self._say(beat.message, lambda: self._next_beat(self).message)
        self.plan(is_busy=beat.is_busy)
        if self.is_open and self._dead_timer is None:
            is_behind = beat.is_behind or self.has_more or self._breath is not None
            wait = self._timing.dead_large if is_behind else self._timing.dead
            self._dead_timer = self._loop.call_later(wait.total_seconds(), self._die)

    def _die(self) -> None:
        if not self.over.done():
            log.debug("The connection to Duale AI was cut: no answer to a heartbeat.")
        self.end(Ending.CUT)

    def _stop_timers(self) -> None:
        for timer in (self._beat_timer, self._dead_timer):
            if timer is not None:
                timer.cancel()

    def answered(self, number: int) -> None:
        """Let the next pieces go. The answer to an earlier heartbeat would let them pile up."""
        if self._breath is not None and number >= self._breath[0]:
            self._breath[1].set()
            self._breath = None

    # What Duale AI says

    async def _listen(self) -> None:
        async for message in self._connection.heard():
            # Anything proves that the connection works, also a piece of a long message.
            if self._dead_timer is not None:
                self._dead_timer.cancel()
                self._dead_timer = None
            if message is not None:
                self._hear(self, message)
        if not self.over.done():
            log.debug("The connection to Duale AI was cut: WebSocket code %s.", self._connection.close_code)
        self.end(Ending.CUT)
