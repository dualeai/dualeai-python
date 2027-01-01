"""What the log says of a call. Never the value of an input, nor a result, except in the text of an error."""

import contextvars
import logging
from dataclasses import dataclass
from typing import Final

from dualeai._log import log
from dualeai.models.bridge import ToolRunEndReason, ToolRunError
from dualeai.tools._contract import RefusedInput
from dualeai.tools.errors import another_host_asked, format_tool_error, in_line, own_lines, text_of
from dualeai.tools.run import Outcome
from dualeai.tools.serialization import TooLongError

LOST: Final = "lost"
"""Duale AI refused the whole registration."""

_FOR_NOTHING: Final[dict[str, str]] = {
    ToolRunEndReason.answered: "another run gave its answer first",
    ToolRunEndReason.moved: "another host has the call",
    ToolRunEndReason.time_limit: "its time limit had passed",
    ToolRunEndReason.task_ended: "its Task had ended",
    ToolRunEndReason.access_lost: "whoever started the Task no longer has access",
    ToolRunEndReason.tool_gone: "no running host had the Tool any more",
    ToolRunEndReason.hosts_lost: "several hosts stopped while they ran the call",
    ToolRunEndReason.unknown: "Duale AI does not know this run",
    LOST: "this host may no longer serve it",
}

_ROUNDED_FROM: Final = 9.95
"""From 10 s on, a tenth of a second says nothing. Not 10 itself: 9.96 would be written `10.0 s`."""


def measured(seconds: float) -> str:
    """Write a time that was measured."""
    return f"{seconds:.1f} s" if seconds < _ROUNDED_FROM else f"{seconds:.0f} s"


def limit(seconds: float) -> str:
    """Write a time limit."""
    return f"{round(seconds, 1):g} s"


@dataclass(frozen=True)
class CallLines:
    """The lines of one call. Each one has its whole IDs, which find the call again."""

    tool: str
    started_by: str
    task_id: str
    tool_call_id: str
    variables: contextvars.Context
    """Those of the caller, for a log that reads a `ContextVar`."""

    def _say(self, level: int, line: str, *, error: BaseException | None) -> None:
        self.variables.copy().run(
            log.log,
            level,
            '"%s" %s (%s, Task %s, call %s)',
            self.tool,
            line,
            self.started_by,
            self.task_id,
            self.tool_call_id,
            exc_info=None if error is None else (type(error), error, own_lines(error)),
            extra={"task_id": self.task_id, "tool_call_id": self.tool_call_id},
        )

    def again(self, run: int) -> None:
        """Say that another run of this call came before."""
        self._say(logging.INFO, f"starts again, run {run}.", error=None)

    def answered(self, seconds: float) -> None:
        """Say that the result counted."""
        self._say(logging.INFO, f"answered in {measured(seconds)}.", error=None)

    def without_value(self, outcome: Outcome) -> None:
        """Say why the model gets no value from a function that ended."""
        error = outcome.error
        if error is None:
            return
        asked = another_host_asked(error)
        if asked is not None:
            # With the error behind it, of `raise TryAnotherHost("…") from error`.
            self._released(in_line(text_of(asked)), cause=asked.__cause__)
        elif isinstance(error, RefusedInput):
            # The model reads why.
            self._say(logging.WARNING, f"did not run: wrong input{error.inputs and f' {error.inputs}'}.", error=None)
        elif isinstance(outcome.result, ToolRunError):
            what = in_line(text_of(error) if isinstance(error, TooLongError) else format_tool_error(error))
            self._say(logging.ERROR, f"failed after {measured(outcome.seconds)}: {what}.", error=error)

    def stopping(self) -> None:
        """Say that this host stops before the function ends: another one runs the call again."""
        self._released("this host stops", cause=None)

    def _released(self, why: str, *, cause: BaseException | None) -> None:
        self._say(logging.WARNING, f"released the call{why and f': {why}'}.", error=cause)

    def after(self, error: BaseException) -> None:
        """Say what a function raised once its call was over: it can explain why it was late."""
        self._say(logging.DEBUG, "ended after its call.", error=error)

    def late(self, given: float, slots: int | None) -> None:
        """Say what a function does after its time limit. It keeps one of `slots`, or `None`: it has ended."""
        ending = "was cancelled" if slots is None else f"still runs: it keeps 1 of {slots} slots"
        self._say(logging.WARNING, f"gave no answer in {limit(given)}, and {ending}.", error=None)

    def never_started(self, given: float, running: int | None) -> None:
        """Say that `running` calls took every slot until its time limit, or `None`: one was free, and the start came
        too late."""
        others = "1 call runs" if running == 1 else f"{running} calls run"
        line = f"waited {limit(given)} for a free slot, and was not started: {others}."
        if running is None:
            line = f"was not started: its time limit of {limit(given)} had passed."
        self._say(logging.WARNING, line, error=None)

    def for_nothing(self, seconds: float, why: str) -> None:
        """Say that the result does not count."""
        # A later version of Duale AI can have another word.
        reason = _FOR_NOTHING.get(why, "Duale AI no longer waits for it")
        self._say(logging.WARNING, f"ended after {seconds:.1f} s, for nothing: {reason}.", error=None)

    def without_receipt(self, seconds: float) -> None:
        """Say that nobody here can know whether the result counted."""
        line = f"ended after {seconds:.1f} s, and Duale AI did not say whether its answer counted."
        self._say(logging.WARNING, line, error=None)
