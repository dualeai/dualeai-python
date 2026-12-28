"""What the model reads when a function fails."""

from typing import Final

from annotated_types import MaxLen

from dualeai.models.bridge import BridgeToolResultError

_LONGEST: Final = next(
    rule.max_length for rule in BridgeToolResultError.model_fields["message"].metadata if isinstance(rule, MaxLen)
)
"""The bound of Duale AI, in characters."""


def format_tool_error(error: BaseException) -> str:
    """Write the name and the message of the error. Never the cause nor the traceback, which can hold secrets."""
    name = type(error).__name__
    try:
        message = str(error)
    except Exception:  # noqa: BLE001 -- the author of the function wrote it: the model still needs an answer
        message = ""
    return shortened(f"{name}: {message}" if message else name)


def shortened(text: str) -> str:
    """Give the text as Duale AI accepts it from a function that failed."""
    text = whole_characters(text)
    return text if len(text) <= _LONGEST else f"{text[: _LONGEST - 1]}…"


def whole_characters(text: str) -> str:
    """Replace half a character, such as one of a cut emoji: Duale AI would refuse the whole answer."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
