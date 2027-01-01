"""What `serve_tools()` does to the process: it shows the log, and hears the signals that end the process."""

import asyncio
import logging
import os
import signal
import socket
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from types import FrameType
from typing import Final, TypeAlias

from dualeai._log import log
from dualeai.tools._contract import HostedTool
from dualeai.tools.lines import limit

_ENDINGS: Final = (signal.SIGTERM, signal.SIGINT)
"""What asks a process to end: an orchestrator, then Ctrl+C."""


def tell_serving(tools: Mapping[str, HostedTool], agent_id: str, most_at_once: int) -> None:
    """Say what this process serves."""
    log.info(
        "Serving %s of Agent %s from %s (%d): %s. Up to %s at once.",
        "1 Tool" if len(tools) == 1 else f"{len(tools)} Tools",
        agent_id,
        socket.gethostname(),
        os.getpid(),
        ", ".join(f"{name} ({limit(tool.timeout.total_seconds())})" for name, tool in tools.items()),
        "1 call" if most_at_once == 1 else f"{most_at_once} calls",
    )


class _Shown:
    """Shows the lines of the SDK when nothing else would: by default, Python writes no `INFO` anywhere.

    Once, for every `serve_tools()` that runs in the process.
    """

    def __init__(self) -> None:
        self._turn = threading.Lock()
        """Each `serve_tools()` can have a thread of its own."""
        self._count = 0
        self._handler: logging.Handler
        self._chosen = logging.NOTSET

    def __enter__(self) -> None:
        """Begin with the first one."""
        root, own = logging.getLogger(), log.logger
        with self._turn:
            self._count += 1
            if self._count > 1:
                return
            handler = self._handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
            # Looked at for each line: the logging can be set up after this.
            handler.addFilter(lambda _: not root.handlers and own.handlers == [handler])
            own.addHandler(handler)
            self._chosen = own.level
            # A level that somebody chose stays. This one is Python's own.
            if (own.level, root.level) == (logging.NOTSET, logging.WARNING):
                own.setLevel(logging.INFO)

    def __exit__(self, *_: object) -> None:
        """Leave the log as it was, with the last one."""
        with self._turn:
            self._count -= 1
            if self._count == 0:
                log.logger.removeHandler(self._handler)
                log.logger.setLevel(self._chosen)


LINES_SHOWN: Final = _Shown()


class _Signals:
    """Hears the signals that end the process, for every `serve_tools()` that runs in it."""

    def __init__(self) -> None:
        self._process = 0
        self._stops: list[Callable[[], None]] = []
        self._earlier: dict[int, _Handler] = {}
        """The handlers that this one stands in for."""
        self._is_stopping = False

    def add(self, stop: Callable[[], None]) -> None:
        """Call `stop` at the next signal."""
        if self._process != os.getpid():
            # What the parent of a forked process serves is not here.
            self._process, self._is_stopping = os.getpid(), False
            self._stops.clear()
        self._stops.append(stop)
        for number in _ENDINGS:
            if number not in self._earlier:
                # Not `loop.add_signal_handler()`, which waits until a function that holds the event loop has ended.
                self._earlier[number] = signal.signal(number, self._hear)

    def remove(self, stop: Callable[[], None]) -> None:
        """Give the signals back with the last one."""
        self._stops.remove(stop)
        if self._stops:
            return
        self._is_stopping = False
        for number in _ENDINGS:
            handler = self._earlier.pop(number)
            # Somebody else can have changed it meanwhile.
            if signal.getsignal(number) == self._hear:
                _hand_over(number, handler)

    def _hear(self, number: int, frame: FrameType | None) -> None:
        handler = self._earlier[number]
        if self._is_stopping or self._process != os.getpid():
            # The second signal ends the process at once. One that was forked, and serves nothing, ends as before.
            _hand_over(number, signal.SIG_DFL if self._is_stopping else handler)
            os.kill(os.getpid(), number)
            return
        self._is_stopping = True
        for stop in self._stops:
            stop()
        # Whoever listened before, such as a web server, has its own work to do at the signal.
        if callable(handler) and not _ends_by_itself(handler):
            handler(number, frame)


_Handler: TypeAlias = Callable[[int, FrameType | None], object] | int | None
_SIGNALS: Final = _Signals()


def _hand_over(number: int, handler: _Handler) -> None:
    # `None` is a handler that Python did not set.
    signal.signal(number, signal.SIG_DFL if handler is None else handler)


@contextmanager
def signals_heard(stop: Callable[[], None]) -> Generator[None]:
    """Call `stop` at the first signal that ends the process. The second one ends it at once."""
    if threading.current_thread() is not threading.main_thread():
        # Python gives the signals to the main thread alone.
        yield
        return
    _SIGNALS.add(stop)
    try:
        yield
    finally:
        _SIGNALS.remove(stop)


def _ends_by_itself(handler: object) -> bool:
    """Tell the handlers of Python for Ctrl+C: they would cancel `serve_tools()` while its functions still run."""
    owner = getattr(getattr(handler, "func", None), "__self__", None)
    return handler is signal.default_int_handler or isinstance(owner, asyncio.Runner)
