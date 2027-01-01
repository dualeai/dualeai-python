"""The log of the SDK. What the developer does with it, such as a filter that raises, never ends the work of the SDK."""

import atexit
import contextvars
import logging
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from contextlib import suppress
from datetime import timedelta
from functools import partial
from queue import SimpleQueue
from types import TracebackType
from typing import Final, TypeAlias

_Fault: TypeAlias = BaseException | tuple[type[BaseException], BaseException, TracebackType | None] | None


_PROCESS_ENDS: Final = threading.Event()
"""Python then waits for the handler that writes a line, and would wait for each line that follows."""
atexit.register(_PROCESS_ENDS.set)


class Writer:
    """Writes the lines of others from a thread of its own, in their order: a slow handler then holds nothing else.

    The thread ends with its last user. Python has the same in `logging.handlers`, which takes the error out of each
    line.
    """

    def __init__(self) -> None:
        self._work: SimpleQueue[Callable[[], object] | Future[None]] = SimpleQueue()
        """What to do, or what `leave()` gave to a user that goes."""
        self._users = 0
        self._next, self._turn = threading.Lock(), threading.Lock()
        """The thread takes both for each line, and gives the first one back before it writes: whoever takes that one is
        next. Python gives a single lock to anybody, and most often to the thread that just had it."""

    def join(self) -> None:
        """Become a user."""
        with self._next:
            if not self._users:
                # Not a pool: Python would wait for all its lines before it ends the process.
                threading.Thread(target=self._live, name="dualeai: log", daemon=True).start()
            self._users += 1

    def leave(self) -> Future[None]:
        """Be a user no more, after the lines so far. The result says when: if it was the last user, the next one then
        starts a new thread."""
        left: Future[None] = Future()
        self._work.put(left)
        return left

    def do(self, work: Callable[[], object]) -> None:
        """Do something after what was asked for before."""
        self._work.put(work)

    def written(self) -> Future[None]:
        """Say when the lines so far are out."""
        done: Future[None] = Future()
        self.do(partial(done.set_result, None))
        return done

    def pause(self, patience: timedelta) -> Callable[[], None]:
        """Hold the thread between two lines, and give what lets it go on. It goes on if a line takes longer."""
        until = time.monotonic() + patience.total_seconds()
        held = [one for one in (self._next, self._turn) if one.acquire(timeout=max(0.0, until - time.monotonic()))]

        def go_on() -> None:
            for one in held:
                one.release()

        return go_on

    def _live(self) -> None:
        while True:
            work = self._work.get()
            if _PROCESS_ENDS.is_set():
                return
            with self._next:
                if isinstance(work, Future):
                    self._users -= 1
                    work.set_result(None)
                    if not self._users:
                        return
                    continue
                self._turn.acquire()
            try:
                work()
            finally:
                self._turn.release()


_OF_THREAD: Final = threading.local()
"""`writer`, in a thread that has one."""


class _Log(logging.LoggerAdapter[logging.Logger]):
    """Writes to the logger `dualeai`. Python itself lets the fault of a filter reach whoever writes the line."""

    def __init__(self, logger: logging.Logger) -> None:
        super().__init__(logger)
        self.writer = Writer()
        """One for the process: every line waits for the same handlers."""

    def log(  # ty: ignore[incompatible-method-override] -- what the SDK gives, and no more
        self, level: int, msg: str, *args: object, exc_info: _Fault = None, extra: Mapping[str, object] | None = None
    ) -> None:
        """Write a line. Every other method comes here."""
        if not self.logger.isEnabledFor(level):
            return
        if isinstance(exc_info, BaseException):
            exc_info = (type(exc_info), exc_info, exc_info.__traceback__)
        try:
            # The line belongs to whoever called this, and has the time of now.
            file, number, function, _ = self.logger.findCaller(stacklevel=2)
            record = self.logger.makeRecord(self.logger.name, level, file, number, msg, args, exc_info, function, extra)
        except Exception:  # noqa: BLE001 -- whatever the record factory of somebody else raises
            _tell_fault(logging.LogRecord(self.logger.name, level, "", 0, msg, args, None))
            return
        writer = getattr(_OF_THREAD, "writer", None)
        if writer is None:
            self._write(record, Exception)
        else:
            # There, nobody hears of a `SystemExit` either.
            writer.do(partial(contextvars.copy_context().run, self._write, record, BaseException))

    def write_beside(self) -> None:
        """Give every line of this thread to the writer, which this thread uses."""
        _OF_THREAD.writer = self.writer

    def _write(self, record: logging.LogRecord, faults: type[BaseException]) -> None:
        try:
            self.logger.handle(record)
        except faults:
            _tell_fault(record)


def _tell_fault(record: logging.LogRecord) -> None:
    # A process without `sys.stderr` works too.
    with suppress(Exception):
        # As Python does for the fault of a handler: on `sys.stderr`, with the line that was lost.
        logging.Handler().handleError(record)


log: Final = _Log(logging.getLogger("dualeai"))
