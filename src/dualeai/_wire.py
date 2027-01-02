"""Reads what Duale AI sends, and checks what the SDK sends.

The generated models refuse all that they do not name, which is right for what the SDK sends. For an answer, an
installed version must keep working when Duale AI adds a field or a word. So each answer is read by a twin of its model,
derived from it with the public tools of pydantic, which skips an unknown field and keeps an unknown word as text. A
wrong type is refused by both. The rejected way, to change the schema that pydantic builds inside, breaks between its
minor versions.
"""

import operator
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from enum import Enum
from functools import cache
from typing import Annotated, Union, get_args, get_origin

from annotated_types import MaxLen
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError, create_model
from pydantic_core import from_json
from typing_extensions import TypeAliasType, TypeForm, TypeVar

from dualeai.exceptions import DualeAIConnectionError

ModelT = TypeVar("ModelT", bound=BaseModel)


def read_wire_model(model: type[ModelT], data: bytes | str, what: str) -> ModelT:
    """Give an answer of Duale AI, checked. `what` names it in the error, which never quotes a value."""
    # Neither error is raised inside its `except`: the one of the library would stay beside it, and quotes the answer.
    try:
        return _twin(model).model_validate(from_json(data, allow_inf_nan=False))
    except ValidationError as error:
        path = error.errors(include_url=False, include_context=False, include_input=False)[0]["loc"]
        where = place(what, path, property_names(model.model_json_schema()))
    except ValueError:
        where = f"{what} is not JSON"
    raise unreadable(where)


def clock_gap(date: str) -> timedelta:
    """Say how far Duale AI is ahead of the clock of this computer. `date` is the header of an encrypted answer."""
    return parsedate_to_datetime(date) - datetime.now(UTC)


def unreadable(where: str) -> DualeAIConnectionError:
    """Give the error of an answer that no new try repairs. `where` names the place, never the value."""
    return DualeAIConnectionError(
        f'Duale AI sent an answer that this version of the SDK cannot read: {where}. Update the package "dualeai".'
    )


def place(what: str, path: tuple[int | str, ...], names: frozenset[str]) -> str:
    """Write a place up to the first name that is not declared: it can be a key of the customer's data."""
    for part in path:
        if isinstance(part, int):
            what += f"[{part}]"
        elif part in names:
            what += f".{part}"
        else:
            break
    return what


def property_names(part: JsonValue) -> frozenset[str]:
    """Give the name of every field that a schema declares, at any depth."""
    if isinstance(part, list):
        return frozenset[str]().union(*(property_names(one) for one in part))
    if not isinstance(part, dict):
        return frozenset()
    fields = part.get("properties")
    own = frozenset(fields if isinstance(fields, dict) else ())
    return own.union(*(property_names(one) for one in part.values()))


def most_characters(model: type[BaseModel], field: str) -> int:
    """Read how long a text can be for Duale AI."""
    return next(rule.max_length for rule in model.model_fields[field].metadata if isinstance(rule, MaxLen))


def largest(size: TypeForm[int]) -> int:
    """Read how large a size can be for Duale AI."""
    return TypeAdapter(size).json_schema()["maximum"]


def wire_bytes(message: BaseModel) -> bytes:
    """Write one message as it travels."""
    # `serialize_as_any` writes each value by the type that it has. Otherwise, the model tries each type of JSON. The
    # serializer itself gives bytes: `model_dump_json` would make a text of them, to encode again.
    return message.__pydantic_serializer__.to_json(message, by_alias=True, exclude_unset=True, serialize_as_any=True)


def checked_request(model: type[ModelT], fields: Mapping[str, object], names: Mapping[str, str]) -> ModelT:
    """Build a request, or say which option is refused and what it takes, never its value.

    `names` gives the option that a field comes from, when its name differs.
    """
    try:
        return model.model_validate(fields)
    except ValidationError as error:
        errors = error.errors(include_url=False, include_input=False)
    # When a value can have one of several types, there is an error for each: the one of the type that it has says more.
    wrong = min(errors, key=lambda one: (one["loc"][:1] != errors[0]["loc"][:1], _is_another_type(one["type"])))
    # Not raised inside the `except`: the error of the library would stay beside it, and quotes the value.
    declared = property_names(model.model_json_schema())
    # The library also names the types that it tried, and a key can be the customer's data.
    known = [part for part in wrong["loc"] if isinstance(part, int) or part in declared]
    option = "".join(f"[{part}]" if isinstance(part, int) else f".{names.get(part, part)}" for part in known)
    kind = TypeError if _is_another_type(wrong["type"]) else ValueError
    why = wrong["msg"].removeprefix("Value error, ")
    # The library would quote the whole pattern.
    never = re.fullmatch(r"\^\[\^(.+)\]\*\$", wrong.get("ctx", {}).get("pattern", ""))
    if never is not None:
        why = f"it cannot hold any of the characters {never[1]}"
    raise kind(f'"{option.removeprefix(".")}" is refused: {why}.')


def _is_another_type(error: str) -> bool:
    return error.endswith("_type") or error == "none_required"


class _Open(BaseModel):
    model_config = ConfigDict(extra="ignore")


@cache
def _twin(model: type[ModelT]) -> type[ModelT]:
    """Give the open twin of a model."""
    fields = {name: (_open(field.annotation), field) for name, field in model.model_fields.items()}
    # `_Open` comes last: pydantic lets the last base win, so its `extra="ignore"` replaces the refusal of the model.
    # The rules of the model stay, and a twin is an instance of it.
    return create_model(model.__name__, __base__=(model, _Open), **fields)  # ty: ignore[no-matching-overload] -- types that exist only at run time


def _open(annotation: object) -> object:
    """Give the same type, whose models skip an unknown field and whose lists of words take another word."""
    opened = annotation
    origin, parts = get_origin(annotation), get_args(annotation)
    if isinstance(annotation, TypeAliasType):
        # The one of the models refuses a whole number that JavaScript rounds, and a result can hold one. Nothing else
        # is left to check: `from_json` gives only JSON, and a second look at each value costs more than to read it.
        opened = object if annotation.__name__ == "JsonValue" else _open(annotation.__value__)
    elif isinstance(annotation, type) and issubclass(annotation, Enum):
        words = operator.or_(annotation, str)
        opened = Annotated[words, Field(union_mode="left_to_right")]
    elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
        opened = _twin(annotation)
    elif origin is Annotated:
        opened = Annotated[_open(parts[0]), *parts[1:]]
    elif origin is Union:
        opened = Union[tuple(map(_open, parts))]  # noqa: UP007 -- a value, not a type
    elif origin in (list, dict):
        opened = origin[tuple(map(_open, parts))]
    return opened
