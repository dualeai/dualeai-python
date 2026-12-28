"""What a developer gives as `result=`, or as the inputs of a Tool, written as JSON Schema."""

import re
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Final, Generic, TypeGuard, get_origin

from pydantic import JsonValue, PydanticUndefinedAnnotation, PydanticUserError, TypeAdapter, ValidationError
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaWarningKind
from pydantic_core import PydanticSerializationError, from_json, to_json
from typing_extensions import TypeForm, TypeIs, TypeVar

from dualeai._wire import place, property_names
from dualeai.exceptions import ResultValidationError
from dualeai.models.bridge import BridgeTaskResult
from dualeai.models.response_format import JsonSchemaResponseFormat, PredefinedResponseFormat
from dualeai.types import ResultIssue

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)

LARGEST_WHOLE_NUMBER: Final = 2**53 - 1
"""Duale AI refuses a whole number beyond it in a JSON Schema: other languages do not hold it exactly."""
_BOUNDS: Final = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_TYPES: Final = ("object", "array", "string", "number", "integer", "boolean", "null")
_FIRST_PLACES: Final = 5
_FORMS: Final = (
    'a type, such as list[str] or a model of pydantic, a JSON Schema with a "type" at its root, or a word such as '
    '"markdown".'
)


@dataclass(frozen=True)
class ResultReader(Generic[T_co]):
    """What one request asked for, and how its result is read."""

    response_format: PredefinedResponseFormat | JsonSchemaResponseFormat | None
    """What the request carries. `None` when the developer asked for nothing."""
    read: Callable[[BridgeTaskResult, str], T_co]
    """Give the result of the Task that has this ID, checked."""
    to_json: Callable[[object], bytes]
    """Write a result that was read, for a page."""

    @property
    def is_text(self) -> bool:
        """Whether the Task gives text, not data."""
        return not isinstance(self.response_format, JsonSchemaResponseFormat)


def result_reader(result: object) -> ResultReader[object]:
    """Read the option `result`. A `TypeError` or a `ValueError` says what to correct, before any request."""
    if result is None:
        return ResultReader(response_format=None, read=_text_of, to_json=to_json)
    if isinstance(result, str):
        words = list(PredefinedResponseFormat)
        if result not in words:
            raise ValueError(f'"result" has no word "{result}". It takes {", ".join(words)}.')
        return ResultReader(response_format=PredefinedResponseFormat(result), read=_text_of, to_json=to_json)
    if isinstance(result, Mapping):
        return _data_reader(_plain_schema(result), None)
    if _is_type(result):
        return _data_reader(*described(result, "result"))
    raise TypeError(f'"result" takes {_FORMS}')


def _text_of(result: BridgeTaskResult, _: str) -> str:
    # A Task that was opened without the type of its request can hold data: its JSON is the text of it.
    return to_json(result.validated_data).decode() if result.completion is None else result.completion


def _data_reader(schema: dict[str, JsonValue], adapter: TypeAdapter[object] | None) -> ResultReader[object]:
    """Read data. Without an adapter, for a plain JSON Schema, Duale AI alone has checked it."""
    # Duale AI gives an object: any other result travels as `{"value": …}`.
    wrapped = schema.get("type") != "object"

    def read(result: BridgeTaskResult, task_id: str) -> object:
        held: object = result.completion if result.validated_data is None else result.validated_data
        if wrapped and _is_object(held) and "value" in held:
            held = held["value"]
        if adapter is None:
            return held
        try:
            # From JSON, where a text can be a date, even for a strict model.
            return adapter.validate_json(to_json(held))
        except ValidationError as error:
            found = error.errors(include_url=False, include_context=False, include_input=False)
        # Not raised inside the `except`: the error of the library would stay beside it, and quotes the result.
        names = property_names(schema)
        places = list(dict.fromkeys(place("result", one["loc"], names) for one in found))
        more = ", …" if len(places) > _FIRST_PLACES else ""
        raise ResultValidationError(
            f"The result of the Task {task_id} does not have the type that was asked for: "
            f'{", ".join(places[:_FIRST_PLACES])}{more}. "issues" says how, and "result" keeps it.',
            issues=[ResultIssue(path=one["loc"], message=one["msg"]) for one in found],
            result=held,
            task_id=task_id,
        )

    return ResultReader(
        response_format=_checked_format(_wrap(schema) if wrapped else schema),
        read=read,
        to_json=to_json if adapter is None else lambda value: adapter.dump_json(value, by_alias=True),
    )


def _checked_format(schema: dict[str, JsonValue]) -> JsonSchemaResponseFormat:
    with suppress(ValidationError):
        return JsonSchemaResponseFormat(json_schema=schema)
    # What passes until here and Duale AI does not take: a number beyond the bound, or one that is not finite.
    raise ValueError(
        f'"result" is refused: its schema has a number that is not finite, or beyond {LARGEST_WHOLE_NUMBER}, which '
        "Duale AI does not take."
    )


class SchemaWriter(GenerateJsonSchema):
    """Leaves out a default that JSON cannot hold, without a warning: the check of the value applies it."""

    ignored_warning_kinds: set[JsonSchemaWarningKind] = {"skipped-choice", "non-serializable-default"}


def described(form: TypeForm[T], option: str) -> tuple[dict[str, JsonValue], TypeAdapter[T]]:
    """Write what a type accepts as JSON Schema, and give what checks a value. `option` is named in the `TypeError`."""
    try:
        adapter = TypeAdapter(form)
        schema = adapter.json_schema(schema_generator=SchemaWriter)
    except (PydanticUserError, PydanticUndefinedAnnotation) as error:
        # Only what is wrong: the advice of the library is about the library.
        reason = re.split(r"[.;] |\n", str(error))[0].rstrip(".")
    else:
        return _root_of(_without_wide_bounds(schema)), adapter
    raise TypeError(
        f'"{option}" cannot be written as JSON Schema. {reason}. Each part must be a type that JSON can hold.'
    )


def _is_type(form: object) -> TypeGuard[TypeForm[object]]:
    """Tell a class or a form of `typing`, such as `int | None`, from any other object."""
    return isinstance(form, type) or get_origin(form) is not None or type(form).__module__.startswith("typing")


def _plain_schema(result: Mapping[object, object]) -> dict[str, JsonValue]:
    try:
        # As it travels: no later change of the developer's object reaches it.
        schema = from_json(to_json(dict(result), inf_nan_mode="constants"))
    except PydanticSerializationError as error:
        raise TypeError(f'"result" is not JSON: {error}.') from None
    if not _says_what_it_accepts(schema):
        raise TypeError(
            '"result" is a JSON Schema that does not say at its root what it accepts, such as {"type": "object", …}. '
            f"It takes {_FORMS}"
        )
    return schema


def _says_what_it_accepts(schema: Mapping[str, JsonValue]) -> bool:
    """Refuse `{"supplier": "string"}`: it says nothing, and would accept anything."""
    if "type" in schema:
        given = schema["type"]
        return all(one in _TYPES for one in (given if isinstance(given, list) else [given]))
    return any(word in schema for word in ("$ref", "const", "enum", "anyOf", "oneOf", "allOf"))


def _wrap(schema: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Put a schema in the field `value` of an object. `$defs` stays at the root: what other references name moves."""
    beside = {name: schema[name] for name in ("$schema", "$id", "$defs") if name in schema}
    value = {name: part for name, part in schema.items() if name not in beside}
    return {
        **{name: _moved(part) for name, part in beside.items()},
        "type": "object",
        "properties": {"value": _moved(value)},
        "required": ["value"],
        "additionalProperties": False,
    }


def _moved(part: JsonValue) -> JsonValue:
    if isinstance(part, list):
        return [_moved(one) for one in part]
    if not isinstance(part, dict):
        return part
    moved = {name: _moved(value) for name, value in part.items()}
    reference = moved.get("$ref")
    if isinstance(reference, str) and reference.startswith("#") and not reference.startswith("#/$defs/"):
        moved["$ref"] = f"#/properties/value{reference[1:]}"
    return moved


def _without_wide_bounds(part: JsonValue) -> JsonValue:
    """Leave out a bound that Duale AI refuses, such as one of 64 bits. The check of the result keeps it."""
    if isinstance(part, list):
        return [_without_wide_bounds(one) for one in part]
    if not isinstance(part, dict):
        return part
    return {
        name: _without_wide_bounds(value)
        for name, value in part.items()
        if not (name in _BOUNDS and isinstance(value, int | float) and abs(value) > LARGEST_WHOLE_NUMBER)
    }


def _root_of(schema: JsonValue) -> dict[str, JsonValue]:
    """Pydantic writes a model that contains itself as a reference to its definition: put that at the root."""
    if not _is_object(schema):
        return {}
    reference, definitions = schema.get("$ref"), schema.get("$defs")
    if not isinstance(reference, str) or not _is_object(definitions):
        return schema
    definition = definitions.get(reference.removeprefix("#/$defs/"))
    beside = {name: part for name, part in schema.items() if name != "$ref"}
    return {**beside, **definition} if _is_object(definition) else schema


def _is_object(value: object) -> TypeIs[dict[str, JsonValue]]:
    return isinstance(value, dict)
