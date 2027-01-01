"""What `@sdk.tool` publishes of a function, and the declarations that it refuses."""

import logging
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, TypedDict
from uuid import UUID

import pytest
from pydantic import BaseModel, Field

from dualeai import DualeAISDK, ToolContext
from dualeai.models.bridge import RegisteredTool, ToolHostHello, ToolHostRegister
from tests.support.desk import answered
from tests.support.live_task import TASKS, LiveTask
from tests.support.platform import Platform, Reply
from tests.support.shared import sdk_on

if TYPE_CHECKING:
    from decimal import Decimal as Price

SOON = timedelta(seconds=5)


@pytest.fixture
def sdk(platform: Platform) -> DualeAISDK:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    return sdk_on(platform)


async def published(platform: Platform, sdk: DualeAISDK) -> list[RegisteredTool]:
    """What Duale AI receives of the declared functions, read by its own rules."""
    async with sdk:
        await sdk.ask("Work.")
    [offer] = offers(platform)
    return offer


def offers(platform: Platform) -> list[list[RegisteredTool]]:
    """Each set of functions that Duale AI received."""
    messages = [*platform.tool_calls.said(ToolHostHello), *platform.tool_calls.said(ToolHostRegister)]
    return [one.tools for message in messages for one in message.registrations if one.tools is not None]


def untitled(schema: object) -> object:
    """Take out the titles that pydantic adds."""
    if isinstance(schema, dict):
        return {name: untitled(part) for name, part in schema.items() if name != "title" or isinstance(part, dict)}
    return [untitled(part) for part in schema] if isinstance(schema, list) else schema


class Line(BaseModel):
    """One line of an order."""

    sku: str
    units: int = Field(1, alias="number of units")


class Row(TypedDict):
    """The one of `typing`."""

    sku: str


@dataclass
class Address:
    city: str


class Speed(Enum):
    slow = "slow"
    express = "express"


async def test_the_model_reads_every_input_with_its_type_its_rules_and_its_default(
    platform: Platform, sdk: DualeAISDK
) -> None:
    @sdk.tool(description="Book a truck for an order.", timeout=timedelta(milliseconds=1500))
    async def book_truck(  # noqa: PLR0917 -- one parameter for each form of an input
        lines: list[Line],
        day: date,
        order: UUID,
        ctx: ToolContext,
        speed: Speed = Speed.slow,
        pallets: Annotated[int, Field(description="Standard pallets.", ge=1, le=33)] = 1,
        *,
        side: Literal["left", "right"] | None = None,
        note: str = Field(default="", alias="note-to-driver"),
    ) -> None: ...

    [one] = await published(platform, sdk)
    assert untitled(one.model_dump(mode="json", by_alias=True, exclude_unset=True)) == (
        {
            "tool": {
                "name": "book_truck",
                "description": "Book a truck for an order.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "lines": {"type": "array", "items": {"$ref": "#/$defs/Line"}},
                        "day": {"type": "string", "format": "date"},
                        "order": {"type": "string", "format": "uuid"},
                        "speed": {"$ref": "#/$defs/Speed", "default": "slow"},
                        "pallets": {
                            "type": "integer",
                            "description": "Standard pallets.",
                            "minimum": 1,
                            "maximum": 33,
                            "default": 1,
                        },
                        "side": {
                            "anyOf": [{"enum": ["left", "right"], "type": "string"}, {"type": "null"}],
                            "default": None,
                        },
                        "note-to-driver": {"type": "string", "default": ""},
                    },
                    "required": ["lines", "day", "order"],
                    "additionalProperties": False,
                    "$defs": {
                        "Line": {
                            "type": "object",
                            "description": "One line of an order.",
                            "properties": {
                                "sku": {"type": "string"},
                                "number of units": {"type": "integer", "default": 1},
                            },
                            "required": ["sku"],
                        },
                        "Speed": {"enum": ["slow", "express"], "type": "string"},
                    },
                },
            },
            "timeout_seconds": 1.5,
        }
    )


async def test_a_plain_text_beside_the_type_of_an_input_describes_it(platform: Platform, sdk: DualeAISDK) -> None:
    @sdk.tool(description="Look at an order.", timeout=SOON)
    def look(
        order: Annotated[str, "The ID of the order."], units: Annotated[int, "By the piece.", Field(ge=1)] = 1
    ) -> None: ...

    [one] = await published(platform, sdk)
    parameters = one.tool.parameters.model_dump(mode="json", by_alias=True, exclude_unset=True)
    assert untitled(parameters["properties"]) == {
        "order": {"type": "string", "description": "The ID of the order."},
        "units": {"type": "integer", "description": "By the piece.", "minimum": 1, "default": 1},
    }


async def test_a_dataclass_is_an_input_whose_fields_the_model_writes(platform: Platform, sdk: DualeAISDK) -> None:
    @sdk.tool(description="Send a truck.", timeout=SOON)
    async def send_truck(to: Address) -> None: ...

    [one] = await published(platform, sdk)
    parameters = one.tool.parameters.model_dump(mode="json", by_alias=True)
    assert untitled(parameters["properties"]) == {"to": {"$ref": "#/$defs/Address"}}
    assert untitled(parameters["$defs"]["Address"]["properties"]) == {"city": {"type": "string"}}


async def test_each_function_has_its_own_name_or_the_one_that_it_is_given(platform: Platform, sdk: DualeAISDK) -> None:
    class Shop:
        def units(self, sku: str) -> int:
            return len(sku)

        @staticmethod
        def opening_hours() -> str:
            return "8 to 18"

    declare = {name: sdk.tool(name=name, description="Look.", timeout=SOON) for name in (None, "count-2")}
    declare[None](Shop().units)
    declare[None](Shop.opening_hours)
    declare["count-2"](lambda: 2)
    inputs = {one.tool.name: list(one.tool.parameters.properties) for one in await published(platform, sdk)}
    # `self` is none of them.
    assert inputs == {"units": ["sku"], "opening_hours": [], "count-2": []}


def test_the_declaration_gives_the_function_itself_back(sdk: DualeAISDK) -> None:
    def units(sku: str) -> int:
        return len(sku)

    assert sdk.tool(description="Count.", timeout=SOON)(units) is units


# What is refused, with what to write instead


def _units() -> int:
    return 3


def _no_type(sku, units=1): ...


def _rest(*skus: str, **options: str) -> None: ...


def _by_position(sku: str, /) -> None: ...


def _for_the_type_checker(price: "Price") -> None: ...


def _a_connection(stock: Iterator[str], where: Path) -> None: ...


def _no_list(skus: [str]) -> None: ...  # ty: ignore[invalid-type-form] -- the mistake itself


def _a_callback(then: Callable[[], None]) -> None: ...


def _reserved(__sku: str) -> None: ...  # noqa: PYI063 -- the name is what is refused


def _reserved_alias(sku: Annotated[str, Field(alias="__sku")]) -> None: ...


def _no_number(weight: float = float("inf")) -> None: ...


class _Desk:
    def units(self, sku: str) -> None: ...


@pytest.mark.parametrize(
    ("function", "told"),
    [
        (_no_type, ['"sku" needs a type.', '"units" needs a type.']),
        (_rest, ['"*skus" takes inputs without a name', '"**options" takes inputs without a name']),
        (_by_position, ['"sku" cannot be given by its name: take the "/" out of the parameters.']),
        (_for_the_type_checker, ["it uses Price, which exists only for the type checker: import it normally."]),
        (
            _a_connection,
            ['"stock" is a ', ", which the model cannot write. Take a text, a number, a list, a dataclass"],
        ),
        (_a_callback, ['"then" is a ', ", which the model cannot write."]),
        (_no_list, ['"skus" is a ', ", which the model cannot write. Take a text, a number, a list, a dataclass"]),
        (_reserved, ['"__sku" needs another name: "__" is reserved at the start.']),
        (_reserved_alias, ['"__sku" needs another name: "__" is reserved at the start.']),
        (_no_number, ['"weight" has a number that JSON cannot hold exactly']),
        (_Desk.units, ["declare it once the object exists, with sdk.tool(…)(the_object.units)."]),
        (len, ["sdk.tool(…) goes above a function written with def."]),
        (_Desk, ["sdk.tool(…) goes above a function written with def."]),
    ],
)
def test_a_function_that_the_model_could_not_call_is_refused_with_what_to_write(
    sdk: DualeAISDK, function: Callable[..., object], told: list[str]
) -> None:
    with pytest.raises(TypeError) as refused:
        sdk.tool(description="Look.", timeout=SOON)(function)
    for words in told:
        assert words in str(refused.value)


@pytest.mark.parametrize(
    ("options", "told"),
    [
        ({"timeout": 5}, '"timeout" takes a duration, such as timedelta(seconds=30).'),
        ({"timeout": timedelta(0)}, '"timeout" goes from above 0 to 3600 seconds.'),
        ({"timeout": timedelta(hours=1, microseconds=1)}, '"timeout" goes from above 0 to 3600 seconds.'),
        ({"timeout": timedelta(hours=1)}, None),
        ({"description": ""}, '"description" is refused: String should have at least 1 character.'),
        ({"name": "look up"}, '"name" is refused: String should match pattern'),
        ({"name": ""}, '"name" is refused: '),
    ],
)
def test_an_option_of_a_declaration_is_refused_by_its_name(
    sdk: DualeAISDK, options: dict[str, object], told: str | None
) -> None:
    given = {"description": "Look.", "timeout": SOON, **options}
    with nullcontext() if told is None else pytest.raises(TypeError, match=re.escape(told)):
        sdk.tool(**given)(_units)  # ty: ignore[invalid-argument-type] -- the refusal is what is tested


def test_all_the_faults_of_a_declaration_are_told_at_once(sdk: DualeAISDK) -> None:
    def lookup(sku, stock: Iterator[str], *rest: str) -> None: ...

    with pytest.raises(TypeError) as refused:
        sdk.tool(description="Look.", timeout=5)(lookup)  # ty: ignore[invalid-argument-type] -- the refusal is what is tested
    assert str(refused.value).split("\n- ") == [
        "lookup() cannot be offered:",
        '"timeout" takes a duration, such as timedelta(seconds=30).',
        '"sku" needs a type.',
        '"stock" is a collections.abc.Iterator[str], which the model cannot write. Take a text, a number, a list, a '
        "dataclass or a model of pydantic, or read it outside of the parameters.",
        '"*rest" takes inputs without a name: write each parameter.',
    ]


def test_a_function_in_the_place_of_the_options_is_refused_with_how_to_write_it(sdk: DualeAISDK) -> None:
    # `@sdk.tool` alone. These are the words of Python, which name the two options.
    with pytest.raises(TypeError, match="missing 2 required keyword-only arguments: 'description' and 'timeout'"):
        sdk.tool(_units)  # ty: ignore[missing-argument, invalid-argument-type] -- the refusal is what is tested
    with pytest.raises(TypeError, match=re.escape('@sdk.tool(description="…", timeout=timedelta(seconds=30))')):
        sdk.tool(_units, description="Look.", timeout=SOON)  # ty: ignore[invalid-argument-type] -- the same


async def test_a_name_is_declared_once_and_a_refused_function_is_not_offered(
    platform: Platform, sdk: DualeAISDK
) -> None:
    look = sdk.tool(name="lookup", description="Look.", timeout=SOON)
    with pytest.raises(TypeError):
        look(_no_type)
    look(lambda: 1)
    with pytest.raises(TypeError, match='"lookup" is declared twice: give one of them another name, with name="…"'):
        look(lambda: 2)
    [one] = await published(platform, sdk)
    assert one.tool.name == "lookup"


class Stock:
    """An object whose method is offered."""

    def lookup(self) -> str:
        """Give the units."""
        return "3 units"


def test_two_objects_or_two_functions_made_by_another_never_replace_each_other(sdk: DualeAISDK) -> None:
    def made() -> Callable[[], str]:
        def lookup() -> str:
            return "3 units"

        return lookup

    for name, two in (("method", (Stock().lookup, Stock().lookup)), ("made", (made(), made()))):
        look = sdk.tool(name=name, description="Look.", timeout=SOON)
        look(two[0])
        with pytest.raises(TypeError, match=f'"{name}" is declared twice'):
            look(two[1])


@pytest.mark.parametrize(
    "script",
    [
        """
for shop in ("Paris", "Lyon"):
    @sdk.tool(description=f"The stock of {shop}.", timeout=timedelta(seconds=5))
    def stock() -> str:
        return shop
""",
        """
@sdk.tool(name="stock", description="The stock of Paris.", timeout=timedelta(seconds=5))
def stock_of_paris() -> str: ...

@sdk.tool(name="stock", description="The stock of Lyon.", timeout=timedelta(seconds=5))
def stock_of_lyon() -> str: ...
""",
    ],
)
def test_a_file_that_gives_one_name_to_two_functions_is_refused(sdk: DualeAISDK, script: str) -> None:
    with pytest.raises(TypeError, match='"stock" is declared twice'):
        exec(script, {"__name__": "__main__", "sdk": sdk, "timedelta": timedelta})


async def test_a_function_written_again_in_a_notebook_replaces_the_one_before_for_the_next_tasks_alone(
    platform: Platform, sdk: DualeAISDK, caplog: pytest.LogCaptureFixture
) -> None:
    cell = """
from datetime import timedelta

@sdk.tool(description="{description}", timeout=timedelta(seconds=5))
def lookup() -> str:
    return "{description}"
"""
    notebook = {"__name__": "__main__", "sdk": sdk}
    versions, tasks = ["Look.", "Look in the store."], ["order-1040", "order-1041"]
    async with sdk:
        for description, task_id in zip(versions, tasks, strict=True):
            exec(cell.format(description=description), notebook)
            LiveTask(platform, task_id)
            await sdk.ask("Work.", task_id=task_id)
        # The first Task still runs. Its model knows the first version alone.
        runs = [await platform.tool_calls.offer("lookup", {}, task_id=task_id) for task_id in tasks]
        assert [(await answered(run))["output"] for run in runs] == versions
    assert [[one.tool.description for one in offer] for offer in offers(platform)] == [[one] for one in versions]
    told = ("dualeai", logging.WARNING, '"lookup" is declared again: the next Tasks call its new version.')
    assert caplog.record_tuples.count(told) == 1


def test_a_typed_dict_that_python_cannot_describe_is_refused_with_the_one_to_take(sdk: DualeAISDK) -> None:
    def lookup(row: Row) -> None: ...

    # https://docs.pydantic.dev/latest/errors/usage_errors/#typed-dict-version
    refused = pytest.raises(TypeError, match="take TypedDict from typing_extensions")
    with refused if sys.version_info < (3, 12) else nullcontext():
        sdk.tool(description="Look.", timeout=SOON)(lookup)
