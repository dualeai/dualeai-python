"""One Tool Call in this process, and the functions that can run it.

The thread of `exchange.py` holds the state of every call, and an event loop of the customer runs the functions. What
the two share is here.
"""

import asyncio
import contextvars
import math
import os
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum, auto
from hashlib import sha256
from typing import TypeVarTuple

from typing_extensions import TypeVar

from dualeai._wire import wire_bytes
from dualeai.context import Context
from dualeai.exceptions import DualeAIError
from dualeai.models.bridge import ToolHostOffer
from dualeai.tool_context import ToolContext
from dualeai.tools._contract import HostedTool
from dualeai.tools.lines import CallLines
from dualeai.tools.run import Outcome, Running

T = TypeVar("T")
Ts = TypeVarTuple("Ts")


class Registration:
    """The functions that one `ask()` or one `serve_tools()` offers. It belongs to the event loop that makes it."""

    def __init__(
        self,
        context: Context,
        tools: Mapping[str, HostedTool],
        *,
        agent_id: str | None,
        task_id: str | None,
        most_at_once: int,
    ) -> None:
        self.context = context
        self.tools = tools
        """By name. Nothing changes them, so every thread reads them."""
        self.published = [tool.published for _, tool in sorted(tools.items())]
        """What Duale AI gets of the functions."""
        # Not checked here: each function was, and Duale AI says itself that there are too many of them.
        written = b",".join(map(wire_bytes, self.published))
        self.size = len(written)
        self.fingerprint = sha256(written).hexdigest()
        self.agent_id = agent_id
        """`None` for the ID of the token's service account."""
        self.task_id = task_id
        """`None` for every Task of the Agent."""
        self.most_at_once = most_at_once
        self.shared_most = most_at_once
        """The smallest number of the clients that share the service token, once Duale AI has accepted the functions."""
        self.variables = contextvars.copy_context()
        """The functions, and the log lines of their calls, see each `ContextVar` that was set before `ask()` or
        `serve_tools()`."""
        self.process = os.getpid()
        """A forked process has nothing to do with the registrations of its parent."""
        self.accepted: Future[str | None] = Future()
        """The ID of the Agent, once Duale AI has accepted the functions. `None` when they were over before."""
        self.over: Future[DualeAIError | None] = Future()
        """Why it ended. `None` when this process ended it."""
        for one in (self.accepted, self.over):
            # Whoever stops waiting cancels no more than its own wait.
            one.set_running_or_notify_cancel()

        # The thread alone changes what follows.
        self.number = 0
        self.closing = False
        """It takes no new call."""
        self.refusal: DualeAIError | None = None
        """Why Duale AI no longer wants it, while its functions end."""
        self.task_ended = False
        """Duale AI says that its Task ended: nothing calls its functions any more."""
        self.forgotten = False
        """Duale AI ended it itself: there is nothing to unregister."""
        self.leaves_at = math.inf
        """Nobody waits for its functions after that, on the clock of `time.monotonic()`."""
        self.acceptance: asyncio.TimerHandle | None = None
        """Until Duale AI accepts it."""
        self.turn: asyncio.TimerHandle | None = None
        """Until the event loop answers."""
        self.mute = False
        """The event loop did not answer in time: a function holds it."""

    async def until_accepted(self) -> str | None:
        """Give the ID of the Agent once Duale AI has accepted the functions, `None` when they are over. Raises why
        Duale AI ended them."""
        agent_id = await end_of(self.accepted)
        if not self.over.done():
            return agent_id
        error = self.over.result()
        if error is not None:
            raise error
        return None

    def do(self, work: Callable[[*Ts], object], *given: *Ts) -> bool:
        """Do something in the event loop. `False` when it is closed: nobody waits for its functions any more."""
        try:
            self.context.loop.call_soon_threadsafe(work, *given)
        except RuntimeError:
            return False
        return True


async def end_of(future: Future[T]) -> T:
    """Wait for a future of another thread."""
    wait = asyncio.wrap_future(future)
    try:
        return await wait
    finally:
        # Otherwise it stays with its future, whose end would then look for this event loop.
        wait.cancel()


class State(Enum):
    """How far a call is in this process. It takes a slot from its offer to its end."""

    OFFERED = auto()
    CONFIRMED = auto()
    WAITING = auto()
    """For the end of another call. Duale AI counts it here already."""
    RUNNING = auto()
    ENDED = auto()
    """The function has ended, or never starts."""


@dataclass(eq=False)
class Call:
    """One run of a Tool Call."""

    offer: ToolHostOffer
    registration: Registration
    lines: CallLines = field(init=False)
    ends_at: float = field(init=False)
    """Its time limit, on the clock of `time.monotonic()`."""
    state: State = State.OFFERED
    named: bool = False
    """Each heartbeat names it, from its confirmation to its receipt or a `stop`. Duale AI counts it here until then."""
    stopped: str | None = None
    """Why Duale AI no longer counts it."""
    given_up: bool = False
    """Its time has passed, or this host gave it back: what the function gives no longer counts."""
    message: bytes | None = None
    """How it ended, until the receipt."""
    has_value: bool = False
    """`message` holds what the function returned: the log says at the receipt whether it counted."""
    has_left: bool = False
    """`message` left once at least: without a receipt, nobody here knows whether it counted."""
    context: ToolContext | None = None
    running: Running | None = None
    """Its function, once it started. The event loop of the function alone touches it."""
    timer: asyncio.TimerHandle | None = None
    seconds: float = 0.0
    """How long the function ran."""

    @property
    def key(self) -> tuple[str, int]:
        """Name it in this process."""
        return self.offer.tool_call_id, self.offer.run

    @property
    def is_waited(self) -> bool:
        """Say whether Duale AI still waits for its end."""
        return self.state is not State.ENDED and self.stopped is None and not self.given_up

    @property
    def limit(self) -> float:
        """Give the time limit in seconds, as Duale AI counted it when it made the offer."""
        return self.offer.remaining_ms / 1000

    def __post_init__(self) -> None:
        self.ends_at = time.monotonic() + self.limit
        offer = self.offer
        self.lines = CallLines(
            offer.tool_name, offer.started_by.id, offer.task_id, offer.tool_call_id, self.registration.variables
        )

    def start(self, context: ToolContext, ended: Callable[[Outcome], None]) -> None:
        """Run its function, in the event loop of the function, then say how it ended."""
        offer, registration = self.offer, self.registration
        tool, held = registration.tools[offer.tool_name], registration.context.timing.held
        running = self.running = Running(tool, offer.input, context, run=offer.run, held=held)

        async def run() -> None:
            ended(await running.outcome())

        registration.context.start(
            run(),
            name=f"running {offer.tool_name} for Task {offer.task_id}",
            # Its own copy: what one call sets, no other one sees.
            variables=registration.variables.copy(),
        )

    def abort(self) -> None:
        """Cancel its function, in the event loop of the function. A plain `def` cannot be stopped."""
        if self.running is not None:
            self.running.abort()
