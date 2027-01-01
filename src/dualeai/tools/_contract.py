"""The declaration of a function: what Duale AI gets of it, and the check of what the model sends."""

import inspect
import json
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import FunctionType, MethodType
from typing import Annotated, Final, get_args, get_origin, get_type_hints

from annotated_types import Le
from pydantic import BaseModel, ConfigDict, Field, JsonValue, PydanticUserError, ValidationError, create_model
from pydantic_core import ErrorDetails, to_json

from dualeai.models.bridge import RegisteredTool
from dualeai.result_schema import LARGEST_WHOLE_NUMBER, SchemaWriter, described
from dualeai.tool_context import ToolContext

_LONGEST: Final = timedelta(
    seconds=min(
        rule.le
        for rule in RegisteredTool.model_fields["timeout_seconds"].metadata
        if isinstance(rule, Le) and isinstance(rule.le, int | float)
    )
)
"""The longest time limit that Duale AI accepts."""


class RefusedInput(TypeError):  # noqa: N818 -- the model reads this name
    """The model reads the whole text, which can quote what it sent. The log takes `inputs` alone."""

    def __init__(self, text: str, inputs: Iterable[object]) -> None:
        super().__init__(text)
        self.inputs = ", ".join(dict.fromkeys(json.dumps(name) for name in inputs))
        """In quotes, which keep a name that the model wrote on its line of the log."""


@dataclass(frozen=True)
class HostedTool:
    """One declared function."""

    function: Callable[..., object]
    timeout: timedelta
    published: RegisteredTool
    """What Duale AI gets of it."""
    arguments: Callable[[Mapping[str, JsonValue], ToolContext], dict[str, object]]
    """Check what the model sent, and give the arguments of the function. A `RefusedInput` says what is refused."""


def compile_tool(function: object, *, name: str | None, description: str, timeout: timedelta) -> HostedTool:
    """Check a declaration at once.

    Its `TypeError` names every fault of the parameters and of `timeout`. Once these are right, it names every fault of
    the name, the description and the schema.
    """
    if not isinstance(function, FunctionType | MethodType):
        raise TypeError(
            "sdk.tool(…) goes above a function written with def. For anything else, write one that calls it."
        )
    faults: list[str] = []
    seconds = _seconds_of(timeout, faults)
    fields, sources = _inputs_of(function, faults)
    if faults:
        raise _refused(function, faults)

    model = create_model("Inputs", __config__=ConfigDict(extra="forbid"), **fields)  # ty: ignore[no-matching-overload] -- types that exist only at run time
    schema, _ = described(model, "the parameters")
    parameters = {
        word: schema[word] for word in ("type", "properties", "additionalProperties", "$defs") if word in schema
    }
    tool = {
        "name": function.__name__ if name is None else name,
        "description": description,
        "parameters": {**parameters, "required": schema.get("required", [])},
    }
    # Duale AI refuses a whole set of functions for one that is wrong, so the form of each is checked here.
    try:
        published = RegisteredTool.model_validate({"tool": tool, "timeout_seconds": seconds})
    except ValidationError as error:
        faults = [_fault(one["loc"], one["msg"]) for one in error.errors(include_url=False, include_input=False)]
    else:
        # Duale AI accepts such a name, then never offers the function to a model.
        taken = published.tool.parameters.properties
        faults = [f'"{one}" needs another name: "__" is reserved at the start.' for one in taken if one[:2] == "__"]
    if faults:
        raise _refused(function, list(dict.fromkeys(faults)))

    def arguments(sent: Mapping[str, JsonValue], context: ToolContext) -> dict[str, object]:
        checked = _checked(model, sent, taken)
        return {name: context if field is None else getattr(checked, field) for name, field in sources.items()}

    return HostedTool(function=function, timeout=timeout, published=published, arguments=arguments)


def _refused(function: FunctionType | MethodType, faults: list[str]) -> TypeError:
    listed = f" {faults[0]}" if len(faults) == 1 else "".join(f"\n- {fault}" for fault in faults)
    return TypeError(f"{function.__name__}() cannot be offered:{listed}")


def _fault(path: tuple[int | str, ...], message: str) -> str:
    """Name the option of `sdk.tool()`, or the parameter, that Duale AI would refuse."""
    if path[:2] != ("tool", "parameters"):
        return f'"{path[1]}" is refused: {message}.'
    # pydantic wrote this part: nothing else in it can be refused.
    where = f'"{path[3]}"' if path[2:3] == ("properties",) else "a type of the parameters"
    return f"{where} has a number that JSON cannot hold exactly, in its default for example."


def _seconds_of(timeout: object, faults: list[str]) -> float:
    if not isinstance(timeout, timedelta):
        faults.append('"timeout" takes a duration, such as timedelta(seconds=30).')
        return 0.0
    if not timedelta(0) < timeout <= _LONGEST:
        faults.append(f'"timeout" goes from above 0 to {_LONGEST.total_seconds():g} seconds.')
    return timeout.total_seconds()


def _inputs_of(
    function: FunctionType | MethodType, faults: list[str]
) -> tuple[dict[str, tuple[object, object]], dict[str, str | None]]:
    """Give the fields that the model writes, and where each argument comes from: its field, or `None` for the SDK."""
    fields: dict[str, tuple[object, object]] = {}
    sources: dict[str, str | None] = {}
    try:
        types = get_type_hints(function, include_extras=True)
    except NameError as error:
        faults.append(f"it uses {error.name}, which exists only for the type checker: import it normally.")
        return fields, sources
    in_a_class = "." in function.__qualname__.rpartition("<locals>.")[2]
    for index, parameter in enumerate(inspect.signature(function).parameters.values()):
        name = parameter.name
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            faults.append(f'"{str(parameter).partition(":")[0]}" takes inputs without a name: write each parameter.')
        elif parameter.kind is parameter.POSITIONAL_ONLY:
            faults.append(f'"{name}" cannot be given by its name: take the "/" out of the parameters.')
        elif name not in types and index == 0 and in_a_class:
            faults.append(
                "it belongs to an object: declare it once the object exists, with "
                f"sdk.tool(…)(the_object.{function.__name__})."
            )
        elif name not in types:
            faults.append(f'"{name}" needs a type.')
        elif _asks_context(types[name]):
            sources[name] = None
        elif (reason := _unwritable(types[name])) is not None:
            faults.append(f'"{name}" is a {_name_of(types[name])}, which the model cannot write. {reason}')
        else:
            # Under a neutral name: pydantic keeps some for itself, such as `copy` or one that starts with "_".
            sources[name] = f"input_{index}"
            default = ... if parameter.default is parameter.empty else parameter.default
            fields[f"input_{index}"] = (_named(types[name], name), default)
    return fields, sources


def _named(annotation: object, name: str) -> object:
    """Give the field of a parameter its name. A name that you chose, with `Field(alias=…)`, comes after it."""
    kind, *notes = get_args(annotation) if get_origin(annotation) is Annotated else (annotation,)
    # A plain text describes the input too. pydantic drops it.
    text = " ".join(note for note in notes if isinstance(note, str)) or None
    return Annotated[(kind, Field(alias=name, description=text), *notes)]  # ty: ignore[invalid-type-form] -- read from the signature


def _asks_context(annotation: object) -> bool:
    """`ToolContext`, or `ToolContext | None`. The SDK fills it, and the model never sees it."""
    return annotation is ToolContext or ToolContext in get_args(annotation)


def _unwritable(annotation: object) -> str | None:
    """Say what to write in place of a type that JSON cannot hold."""
    try:
        # In a model, where the parameter can have a `Field()`.
        model = create_model("Input", value=(annotation, ...))  # ty: ignore[invalid-type-form] -- read from the signature
        model.model_json_schema(schema_generator=SchemaWriter)
    except PydanticUserError as error:
        if error.code == "typed-dict-version":
            return "On Python 3.11, take TypedDict from typing_extensions."
        return (
            "Take a text, a number, a list, a dataclass or a model of pydantic, or read it outside of the parameters."
        )
    return None


def _name_of(annotation: object) -> str:
    return annotation.__name__ if isinstance(annotation, type) else str(annotation)


def _whole(value: JsonValue) -> JsonValue:
    """Write 5.0 as 5. JSON Schema says that both are whole numbers, and a model writes either."""
    if isinstance(value, float) and value.is_integer() and abs(value) <= LARGEST_WHOLE_NUMBER:
        return int(value)
    if isinstance(value, list):
        return [_whole(part) for part in value]
    if isinstance(value, dict):
        return {name: _whole(part) for name, part in value.items()}
    return value


def _checked(model: type[BaseModel], sent: Mapping[str, JsonValue], taken: Collection[str]) -> BaseModel:
    """Check what the model sent. Its error says what is accepted at each place."""
    unknown = [name for name in sent if name not in taken]
    if unknown:
        written, takes = ", ".join(map(json.dumps, unknown)), ", ".join(taken) or "nothing"
        raise RefusedInput(f"{written} is unknown. This function takes: {takes}", unknown)
    try:
        # From JSON, where a text can be a date. Strict: the text "5" is no number.
        return model.model_validate_json(to_json(_whole(dict(sent))), strict=True)
    except ValidationError as error:
        found = error.errors(include_url=False, include_context=False, include_input=False)
    # Not raised inside the `except`: the error of the library would stay beside it, and quotes the value.
    faults = dict.fromkeys(_fault_of(one, sent) for one in found)
    # Never a deeper name for the log: a key can be the customer's data.
    raise RefusedInput("; ".join(faults), [name for one in found for name in one["loc"][:1]])


def _fault_of(error: ErrorDetails, sent: Mapping[str, JsonValue]) -> str:
    """Say one fault. The words that you gave to a check tell the model what to write."""
    path = ""
    value: object = sent
    for part in error["loc"]:
        if isinstance(part, int) and isinstance(value, list):
            path, value = f"{path}[{part}]", value[part]
        # Of a union, the library also names the type that it tried, which the model never wrote.
        elif isinstance(value, Mapping) and (part in value or error["type"] == "missing"):
            path, value = f"{path}.{part}", value.get(part)
    where = json.dumps(path.removeprefix(".")) if path else "The input as a whole"
    return f"{where}: {error['msg'].removeprefix('Value error, ')}"
