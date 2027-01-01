"""What the model reads when a function fails, and what gives a call to another host."""

from types import TracebackType
from typing import Final

from dualeai._wire import most_characters
from dualeai.models.bridge import ToolRunError

_LONGEST: Final = most_characters(ToolRunError, "message")
"""The bound of Duale AI, in characters."""


def own_lines(error: BaseException) -> TracebackType | None:
    """Skip the lines of this package, which say nothing to the author of the function.

    Nothing is left when the package itself refused the call.
    """
    trace = error.__traceback__
    while trace is not None and str(trace.tb_frame.f_globals.get("__name__")).startswith("dualeai."):
        trace = trace.tb_next
    return trace


class TryAnotherHost(BaseException):
    """Raise it from a function that cannot work on this host, before it changes anything: another host gets the call.

    For a fault of this host alone, such as no database connection left. The call can come back to this host after 5
    seconds. The log gets the text, and the error behind it with `raise TryAnotherHost("…") from error`. The model reads
    neither. It is a `BaseException`, so that an `except Exception` of the function lets it pass.
    """


def another_host_asked(error: BaseException) -> TryAnotherHost | None:
    """Find a `TryAnotherHost`, also in the group that an `asyncio.TaskGroup` puts around it."""
    if isinstance(error, BaseExceptionGroup):
        return next(filter(None, map(another_host_asked, error.exceptions)), None)
    return error if isinstance(error, TryAnotherHost) else None


def format_tool_error(error: BaseException) -> str:
    """Write the name and the message of the error. Never the cause nor the traceback, which can hold secrets."""
    name, message = type(error).__name__, text_of(error)
    return shortened(f"{name}: {message}" if message else name)


def text_of(error: BaseException) -> str:
    """Give the message of an error that somebody else wrote: it can fail too."""
    try:
        return str(error)
    except Exception:  # noqa: BLE001 -- the author of the function wrote it: the model still needs an answer
        return ""


def in_line(text: str) -> str:
    """Give a text on one line of the log, without its last full stop."""
    return " ".join(text.split()).removesuffix(".")


def shortened(text: str) -> str:
    """Give the text as Duale AI accepts it from a function that failed."""
    text = whole_characters(text)
    return text if len(text) <= _LONGEST else f"{text[: _LONGEST - 1]}…"


def whole_characters(text: str) -> str:
    """Replace half a character, such as one of a cut emoji: Duale AI would refuse the whole answer."""
    if type(text) is str and text.isascii():
        return text
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
