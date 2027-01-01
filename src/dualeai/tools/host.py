"""The declared functions of one client, and the Tasks that they are offered to."""

import asyncio
import contextvars
import inspect
import os
import types
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Protocol

from dualeai._failures import closed_error, for_caller
from dualeai._log import log
from dualeai.config import Config
from dualeai.context import Context, HostTiming
from dualeai.exceptions import ConfigurationError, DualeAIError
from dualeai.tools._contract import HostedTool, compile_tool
from dualeai.tools.calls import Registration, end_of
from dualeai.tools.exchange import Exchange, leave, register
from dualeai.tools.serve import LINES_SHOWN, signals_heard, tell_serving

_END_OF_HOST: Final = timedelta(seconds=2)
"""For the goodbye of a host, its last log lines and its thread. `close()` waits no longer, and they go on."""

_AT_ONCE: Final = timedelta(0)
"""No time for the functions that still run: nobody waits for what they return."""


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


class DeclaredTools:
    """The declared functions of one client, by name."""

    def __init__(self) -> None:
        self.all: dict[str, HostedTool] = {}
        self._served_by: int | None = None
        """The process that runs `serve_tools()`. A forked one does not."""

    def declare(self, function: object, *, name: str | None, description: str, timeout: timedelta) -> None:
        """Offer a function to the next Tasks."""
        tool = compile_tool(function, name=name, description=description, timeout=timeout)
        called = tool.published.tool.name
        if self._served_by == os.getpid():
            raise TypeError(f'"{called}" is declared after serve_tools(): declare every function before it.')
        earlier = self.all.get(called)
        if earlier is not None:
            if not _written_again(earlier.function, tool.function):
                raise TypeError(f'"{called}" is declared twice: give one of them another name, with name="…".')
            log.warning('"%s" is declared again: the next Tasks call its new version.', called)
        self.all[called] = tool

    @contextmanager
    def served(self) -> Generator[None]:
        """Take the place of the one `serve_tools()` of this client, or refuse."""
        if not self.all:
            raise ConfigurationError(
                "serve_tools() has no function to serve: put @sdk.tool() on one, and import its module first."
            )
        if self._served_by == os.getpid():
            raise ConfigurationError("serve_tools() runs already: one call serves every function.")
        self._served_by = os.getpid()
        try:
            yield
        finally:
            self._served_by = None


class ToolHost(Protocol):
    """Offers the declared functions of one client. The one of `dualeai.testing` runs them itself."""

    declared: DeclaredTools

    async def join(self, context: Context, task_id: str) -> "TaskOffer | None":
        """Offer the functions to a Task before it is handed over: the model could call one that nobody hosts.

        `None` when nothing is offered to this Task alone.
        """
        ...

    async def serve(self, context: Context) -> None:
        """Do `serve_tools()`."""
        ...

    async def close(self, patience: timedelta) -> None:
        """Take no new call, and let the functions that run finish."""
        ...


@dataclass(eq=False)
class Offer:
    """Functions that Duale AI knows, or soon does."""

    registration: Registration
    exchange: Exchange

    @property
    def is_ours(self) -> bool:
        """Tell what this process offers from what its parent did before `os.fork()`."""
        return self.registration.process == os.getpid()

    async def accepted(self, task_id: str) -> None:
        """Wait until Duale AI knows the functions. Raises for the caller of `ask()` when it never does."""
        try:
            agent_id = await self.registration.until_accepted()
        except DualeAIError as error:
            refusal = error
        else:
            # A Task that had ended already is asked for again: it calls nothing, and gives its result once more.
            if self.registration.task_ended:
                return
            # While the functions end, nobody would answer the calls of a new Task.
            if agent_id is not None and not self.registration.closing and self.registration.refusal is None:
                return
            refusal = self.registration.refusal or closed_error(task_id)
        raise for_caller(refusal, task_id)

    async def end(self, patience: timedelta, *, host_stops: bool) -> None:
        """End it, after `patience` for the functions that run. The host goes on when only a Task ended."""
        self.exchange.finish(self.registration, patience, host_stops=host_stops)
        await end_of(self.registration.over)


@dataclass(eq=False)
class TaskOffer(Offer):
    """Functions that are offered to one Task alone."""

    task_id: str
    shelf: "dict[tuple[Context, str], TaskOffer]"
    """Those of the client, by event loop and Task ID. Two calls of `ask()` can name the same Task."""
    askers: int = 0
    """The calls of `ask()` that wait for it."""
    is_taken: bool = False
    """Duale AI has accepted the Task, and says when it ends."""

    def leave(self) -> None:
        """Take the functions back: the request failed, or never left.

        The Task can still be running when no answer came: the same request, sent again, gives it its functions back.
        """
        self.askers -= 1
        if self.askers == 0 and not self.is_taken:
            # First: the same Task can be asked for again before it is over.
            self._forget()
            # Nobody waits for it.
            self.exchange.finish(self.registration, _AT_ONCE, host_stops=False)

    def keep(self) -> None:
        """Offer the functions until Duale AI says that the Task ended, whoever reads it."""
        self.askers -= 1
        if not self.is_taken:
            self.is_taken = True
            self.registration.context.start(
                self._until_over(),
                name=f"offering functions to Task {self.task_id}",
                variables=contextvars.Context(),
            )

    async def _until_over(self) -> None:
        try:
            await end_of(self.registration.over)
        finally:
            self._forget()
            # An event loop can end without `close()`, and before the Task.
            await self.end(_AT_ONCE, host_stops=False)

    def _forget(self) -> None:
        del self.shelf[self.registration.context, self.task_id]


class ConnectedHost:
    """Offers the functions of one client to Duale AI."""

    def __init__(self, most_at_once: int, read: Callable[[], Config], timing: HostTiming) -> None:
        self.declared = DeclaredTools()
        self._most_at_once = most_at_once
        self._read = read
        self._timing = timing
        self._tasks: dict[tuple[Context, str], TaskOffer] = {}
        self._serving: Offer | None = None
        """What `serve_tools()` offers to every Task, while it runs."""
        self._offers: set[Offer] = set()
        """All that is not over yet, for `close()`: also what a Task that just ended leaves."""

    def _registered(self, context: Context, task_id: str | None) -> tuple[Registration, Exchange]:
        if context.client.refused:
            raise closed_error(task_id)
        config = self._read()
        registration = Registration(
            context,
            dict(self.declared.all),
            agent_id=config.agent_id,
            task_id=task_id,
            most_at_once=self._most_at_once,
        )
        exchange = register(self, registration, config, self._timing)
        offer, offers = Offer(registration, exchange), self._offers
        offers.add(offer)
        # Without `self`: the host of a client that nobody closed ends once nobody holds this client.
        registration.over.add_done_callback(lambda _: offers.discard(offer))
        if context.client.refused:
            # Just now, by another thread.
            leave(self)
        return registration, exchange

    async def join(self, context: Context, task_id: str) -> TaskOffer | None:
        """Offer the functions to a Task, unless `serve_tools()` offers them to every one."""
        if not self.declared.all:
            return None
        if self._serving is not None and self._serving.is_ours:
            await self._serving.accepted(task_id)
            return None
        # Another event loop has its own: its functions run there.
        key = context, task_id
        offer = self._tasks.get(key)
        if offer is None:
            offer = self._tasks[key] = TaskOffer(*self._registered(context, task_id), task_id, self._tasks)
            # The Task leaves as soon as Duale AI has the functions: what its request needs comes meanwhile.
            context.start(
                context.transport.prepare("http-bridge"),
                name="preparing a request",
                variables=contextvars.Context(),
            )
        offer.askers += 1
        try:
            await offer.accepted(task_id)
        except BaseException:
            offer.leave()
            raise
        return offer

    async def serve(self, context: Context) -> None:
        """Serve the functions to every Task, until a signal or `close()`."""
        with self.declared.served():
            offer = self._serving = Offer(*self._registered(context, None))
            registration = offer.registration
            try:
                with LINES_SHOWN, signals_heard(offer.exchange.stop):
                    agent_id = await registration.until_accepted()
                    if agent_id is not None:
                        tell_serving(self.declared.all, agent_id, registration.shared_most)
                        error = await end_of(registration.over)
                        if error is not None:
                            raise error
            finally:
                self._serving = None
                # Whoever waits for `serve_tools()` can give up.
                await offer.end(_AT_ONCE, host_stops=True)

    async def close(self, patience: timedelta) -> None:
        """Take no new call, let the functions that run finish, then give the other calls back."""
        ends = [one.end(patience, host_stops=True) for one in tuple(self._offers) if one.is_ours]
        try:
            await asyncio.gather(*ends)
        finally:
            with suppress(TimeoutError):
                async with asyncio.timeout(_END_OF_HOST.total_seconds()):
                    for gone in leave(self):
                        await end_of(gone)
