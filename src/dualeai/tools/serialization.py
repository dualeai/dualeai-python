"""What the model reads of the value that a function returns."""

import json
import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import fields, is_dataclass
from typing import Final

from pydantic import BaseModel, JsonValue
from pydantic.dataclasses import is_pydantic_dataclass
from pydantic_core import PydanticSerializationError, to_jsonable_python
from typing_extensions import TypeAliasType

from dualeai._wire import largest, wire_bytes
from dualeai.models.bridge import (
    ToolHostMessageBytes,
    ToolHostResult,
    ToolRunOutputCharacters,
    ToolRunOutputLevels,
    ToolRunSuccess,
)
from dualeai.result_schema import LARGEST_WHOLE_NUMBER
from dualeai.tools.errors import whole_characters

_BINARY: Final = (bytes, bytearray, memoryview)

_DEEPEST: Final = largest(ToolRunOutputLevels)
"""The objects and lists that a result holds inside one another. Duale AI reads no more."""

_MOST_CHARACTERS: Final = largest(ToolRunOutputCharacters)
"""Of a text, or of the JSON of anything else. Duale AI refuses more."""

MOST_BYTES: Final = largest(ToolHostMessageBytes)
"""Of one message. Duale AI refuses more."""


_Place = TypeAliasType("_Place", "tuple[_Place, int | str] | None")
"""A part of a result: the place of what holds it, then its name or its number there. Only a refusal writes it."""


class TooLongError(Exception):
    """The function ran, and Duale AI would refuse what it returned. The model reads the text alone."""


def result_message(tool: str, message: ToolHostResult) -> bytes:
    """Write how a run ended, as it travels. Raises a `TooLongError` when Duale AI would refuse it."""
    written = wire_bytes(message)
    # To count, the whole result is written again. One byte counts for 6 characters at most, as the one that Python
    # writes `\u007f`, so the bytes prove most results short enough.
    if isinstance(message.result, ToolRunSuccess) and len(written) * 6 > _MOST_CHARACTERS:
        output = message.result.output
        # Duale AI counts the JSON as Python writes it by default, each character outside ASCII as `\uXXXX`.
        length = len(output if isinstance(output, str) else json.dumps(output))
        if length > _MOST_CHARACTERS:
            raise _too_long(tool, f"has {length:,} characters", _MOST_CHARACTERS)
    if len(written) > MOST_BYTES:
        raise _too_long(tool, f"takes {len(written):,} bytes", MOST_BYTES)
    return written


def _too_long(tool: str, size: str, most: int) -> TooLongError:
    return TooLongError(f'The function "{tool}" ran, but its result {size}, and a Tool returns at most {most:,}.')


def tool_success_output(returned: object) -> str | dict[str, JsonValue]:
    """Give text, or an object. Any other value travels as `{"result": …}`. A `TypeError` names what cannot be sent."""
    if isinstance(returned, str):
        return whole_characters(returned)
    output = _written(returned, None, ())
    return output if isinstance(output, dict) else {"result": output}


def _written(value: object, place: _Place, around: tuple[object, ...]) -> JsonValue:
    """Write a value as JSON, part by part, so that a refusal names its place. `around` holds what the value is in."""
    # These types come first: a large result holds them by the thousand.
    if isinstance(value, str):
        return whole_characters(value)
    if value is None or isinstance(value, bool):
        return value
    if type(value) is int or type(value) is float:
        if abs(value) <= LARGEST_WHOLE_NUMBER:
            return value
        if isinstance(value, float) and not math.isfinite(value):
            raise _refused(place, "is not a finite number")
        # A `float` of that size is a whole number too.
        raise _refused(place, "is too big a number to be sent exactly: return it as text")
    for one in around:
        if value is one:
            raise _refused(place, "contains itself, which JSON cannot hold")
    inside = (*around, value)
    if type(value) is not dict and type(value) is not list:
        if isinstance(value, _BINARY):
            # pydantic writes it as text when it is UTF-8, and refuses the rest: the same function would fail with
            # another file.
            raise _refused(place, "is binary data: put it in a Library and return its ID")
        if is_dataclass(value) and not isinstance(value, type) and not is_pydantic_dataclass(type(value)):
            value = {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Mapping):
        _check_depth(inside)
        return {(key := _key(name, place)): _written(part, (place, key), inside) for name, part in value.items()}
    if isinstance(value, Sequence | AbstractSet):
        # A list that the function returns travels in an object.
        inside = inside if around else (None, value)
        _check_depth(inside)
        return [_written(part, (place, index), inside) for index, part in enumerate(value)]
    return _written(_plain(value, place, inside), place, around)


def _check_depth(inside: tuple[object, ...]) -> None:
    if len(inside) > _DEEPEST:
        raise TypeError(
            f"The result holds more than {_DEEPEST} objects and lists inside one another: ask for a smaller part, or "
            "return it as text"
        )


def _key(name: object, place: _Place) -> str:
    """Write the name of a part, such as a number or a date."""
    if isinstance(name, str):
        return whole_characters(name)
    written = _plain({name: None}, place, ())
    return next(iter(written)) if isinstance(written, dict) else str(name)


def _plain(value: object, place: _Place, inside: tuple[object, ...]) -> JsonValue:
    """Have pydantic write a date, a model and the like: a model says how to write its own parts."""
    try:
        return to_jsonable_python(value, by_alias=True, fallback=_as_dict)
    except ValueError:
        # Not raised here: the log would show the error of the library beside ours, and it quotes the value.
        pass
    # The part that is refused has a name of its own.
    parts = value if isinstance(value, BaseModel) else ()
    if is_dataclass(value) and is_pydantic_dataclass(type(value)):
        parts = [(one.name, getattr(value, one.name)) for one in fields(value)]
    for name, part in parts:
        _written(part, (place, name), inside)
    raise _refused(
        place, f"is a {type(value).__name__}, which JSON cannot hold: return text, a number, a list or a plain object"
    )


def _as_dict(value: object) -> object:
    """Write a mapping of another class that a model holds, such as the headers of an answer: pydantic refuses it."""
    if isinstance(value, Mapping):
        return dict(value)
    raise PydanticSerializationError("unknown type")


def _refused(place: _Place, why: str) -> TypeError:
    where = ""
    while place is not None:
        place, part = place
        where = f"[{part}]{where}" if isinstance(part, int) else f".{part}{where}"
    return TypeError(f'"{where.removeprefix(".")}" {why}' if where else f"The result {why}")
