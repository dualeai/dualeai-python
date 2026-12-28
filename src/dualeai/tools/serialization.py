"""What the model reads of the value that a function returns."""

import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import fields, is_dataclass
from typing import Final

from pydantic import BaseModel, JsonValue
from pydantic.dataclasses import is_pydantic_dataclass
from pydantic_core import PydanticSerializationError, to_jsonable_python

from dualeai.result_schema import LARGEST_WHOLE_NUMBER
from dualeai.tools.errors import whole_characters

_BINARY: Final = (bytes, bytearray, memoryview)


def tool_success_output(returned: object) -> str | dict[str, JsonValue]:
    """Give text, or an object. Any other value travels as `{"result": …}`. A `TypeError` names what cannot be sent."""
    if isinstance(returned, str):
        return whole_characters(returned)
    output = _written(returned, "", ())
    return output if isinstance(output, dict) else {"result": output}


def _written(value: object, where: str, around: tuple[object, ...]) -> JsonValue:
    """Write a value as JSON, part by part, so that a refusal names its place. `around` holds what the value is in."""
    if isinstance(value, _BINARY):
        # pydantic writes it as text when it is UTF-8, and refuses the rest: the same function would fail with another
        # file.
        raise _refused(where, "is binary data: put it in a Library and return its ID")
    if any(value is one for one in around):
        raise _refused(where, "contains itself, which JSON cannot hold")
    inside = (*around, value)
    if is_dataclass(value) and not isinstance(value, type) and not is_pydantic_dataclass(type(value)):
        value = {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Mapping):
        return {_key(name, where): _written(part, f"{where}.{name}", inside) for name, part in value.items()}
    if isinstance(value, Sequence | AbstractSet) and not isinstance(value, str):
        return [_written(part, f"{where}[{index}]", inside) for index, part in enumerate(value)]
    plain = _plain(value, where, inside)
    if isinstance(plain, str):
        return whole_characters(plain)
    if isinstance(plain, dict | list):
        return _written(plain, where, inside)
    if isinstance(plain, float) and not math.isfinite(plain):
        raise _refused(where, "is not a finite number")
    if plain is not None and abs(plain) > LARGEST_WHOLE_NUMBER:
        # A `float` of that size is a whole number too.
        raise _refused(where, "is too big a number to be sent exactly: return it as text")
    return plain


def _key(name: object, where: str) -> str:
    """Write the name of a part, such as a number or a date."""
    if isinstance(name, str):
        return whole_characters(name)
    written = _plain({name: None}, where, ())
    return next(iter(written)) if isinstance(written, dict) else str(name)


def _plain(value: object, where: str, inside: tuple[object, ...]) -> JsonValue:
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
        _written(part, f"{where}.{name}", inside)
    raise _refused(
        where, f"is a {type(value).__name__}, which JSON cannot hold: return text, a number, a list or a plain object"
    )


def _as_dict(value: object) -> object:
    """Write a mapping of another class that a model holds, such as the headers of an answer: pydantic refuses it."""
    if isinstance(value, Mapping):
        return dict(value)
    raise PydanticSerializationError("unknown type")


def _refused(where: str, why: str) -> TypeError:
    return TypeError(f'"{where.removeprefix(".")}" {why}' if where else f"The result {why}")
