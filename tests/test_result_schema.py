"""The option `result`: what travels, what comes back, and what is refused before any request."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal
from uuid import UUID

import pytest
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictInt, field_validator
from typing_extensions import TypedDict

from dualeai import DualeAISDK, ResultValidationError, create_sdk
from dualeai.models.response_format import JsonSchemaResponseFormat
from tests.support.live_task import LiveTask
from tests.support.platform import Platform, Received, Reply
from tests.support.shared import sdk_on

TASK = "order-1042"
TASKS = "/v1/hpke/tasks"


class Offer(BaseModel):
    supplier: str
    units: int


class Tree(BaseModel):
    name: str
    children: list["Tree"] = []


@dataclass
class Point:
    x: int


class Names(TypedDict):
    first: str


class Color(Enum):
    red = "red"


class Asked:
    """One Task that asks for a form of result: what Duale AI receives, and what the program gets back."""

    def __init__(self, platform: Platform, sdk: DualeAISDK) -> None:
        self.platform = platform
        self.sdk = sdk
        platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))

    async def sent(self, form: object) -> dict[str, JsonValue]:
        """Give the JSON Schema that the request carries."""
        await self.sdk.ask("Work.", result=form)  # ty: ignore[invalid-type-form] -- every form
        request = self.platform.bodies(TASKS)[-1]
        assert isinstance(request, dict)
        # The generated model accepts it, as the platform does.
        return dict(JsonSchemaResponseFormat.model_validate(request["response_format"]).json_schema)

    async def read(self, form: object, data: object) -> object:
        """Read what Duale AI holds for a Task that gives data."""
        LiveTask(self.platform, TASK).complete(None, data)
        return await self.sdk.open_task(TASK, result=form).result()  # ty: ignore[invalid-type-form] -- every form


@pytest.fixture
async def asked(platform: Platform) -> AsyncIterator[Asked]:
    async with sdk_on(platform) as sdk:
        yield Asked(platform, sdk)


def at(schema: JsonValue, *path: str | int) -> JsonValue:
    """Give one place of a schema."""
    for key in path:
        if isinstance(schema, dict):
            schema = schema[str(key)]
        else:
            assert isinstance(schema, list)
            schema = schema[int(key)]
    return schema


def named_by(schema: JsonValue, *path: str | int) -> JsonValue:
    """Give what the local reference at this place names (RFC 6901)."""
    return at(schema, *str(at(schema, *path, "$ref")).split("/")[1:])


@pytest.mark.parametrize(
    ("form", "data", "value"),
    [
        (Offer, {"supplier": "Acme", "units": 3}, Offer(supplier="Acme", units=3)),
        (Point, {"x": 1}, Point(x=1)),
        (Names, {"first": "Ada"}, {"first": "Ada"}),
        (dict[str, int], {"a": 1}, {"a": 1}),
        (Tree, {"name": "a", "children": [{"name": "b"}]}, Tree(name="a", children=[Tree(name="b")])),
        ({"type": "object", "properties": {"value": {"type": "string"}}}, {"value": "Acme"}, {"value": "Acme"}),
    ],
)
async def test_an_object_travels_as_it_is(asked: Asked, form: object, data: object, value: object) -> None:
    assert (await asked.sent(form))["type"] == "object"
    assert await asked.read(form, data) == value


@pytest.mark.parametrize(
    ("form", "data", "value"),
    [
        (list[Offer], [{"supplier": "Acme", "units": 3}], [Offer(supplier="Acme", units=3)]),
        (bool, False, False),
        (int | None, None, None),
        (Offer | None, {"supplier": "Acme", "units": 3}, Offer(supplier="Acme", units=3)),
        (Literal["yes", "no"], "no", "no"),
        (Color, "red", Color.red),
        (date, "2026-12-28", date(2026, 12, 28)),
        (datetime, "2026-12-28T10:00:00Z", datetime(2026, 12, 28, 10, tzinfo=UTC)),
        (Decimal, "10.10", Decimal("10.10")),
        (UUID, "00000000-0000-0000-0000-000000000001", UUID(int=1)),
        (tuple[int, str], [1, "a"], (1, "a")),
        (Annotated[int, Field(gt=2)], 3, 3),
        ({"type": "array", "items": {"type": "string"}}, ["Acme"], ["Acme"]),
        ({"enum": ["yes", "no"]}, "yes", "yes"),
    ],
)
async def test_any_other_value_travels_inside_an_object_and_comes_back_alone(
    asked: Asked, form: object, data: object, value: object
) -> None:
    schema = await asked.sent(form)
    fields = at(schema, "properties")
    assert isinstance(fields, dict)
    assert list(fields) == ["value"]
    assert (schema["type"], schema["required"], schema["additionalProperties"]) == ("object", ["value"], False)
    assert await asked.read(form, {"value": data}) == value


async def test_an_object_whose_only_field_is_called_value_stays_an_object(asked: Asked) -> None:
    class Held(BaseModel):
        value: str

    assert await asked.read(Held, {"value": "Acme"}) == Held(value="Acme")


async def test_a_strict_model_reads_the_dates_that_json_writes_as_text(asked: Asked) -> None:
    class Strict(BaseModel):
        model_config = ConfigDict(strict=True)
        due: date

    assert await asked.read(Strict, {"due": "2026-12-28"}) == Strict(due=date(2026, 12, 28))


async def test_a_model_that_contains_itself_travels_as_the_object_that_it_is(asked: Asked) -> None:
    schema = await asked.sent(Tree)
    assert (schema["type"], schema["title"]) == ("object", "Tree")
    assert at(named_by(schema, "properties", "children", "items"), "title") == "Tree"


async def test_the_references_of_a_wrapped_schema_still_name_what_they_named(asked: Asked) -> None:
    schema = await asked.sent(list[Tree])
    assert at(named_by(schema, "properties", "value", "items"), "title") == "Tree"
    given = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://example.com/offers",
        "type": "array",
        "items": {"anyOf": [{"$ref": "#/$defs/sku"}, {"$ref": "#/definitions/name"}, {"$ref": "#"}]},
        "$defs": {"sku": {"type": "string", "minLength": 1}},
        "definitions": {"name": {"type": "string", "minLength": 2}},
    }
    wrapped = await asked.sent(given)
    choices = "properties", "value", "items", "anyOf"
    assert named_by(wrapped, *choices, 0) == {"type": "string", "minLength": 1}
    assert named_by(wrapped, *choices, 1) == {"type": "string", "minLength": 2}
    assert at(named_by(wrapped, *choices, 2), "type") == "array"
    # The two that a reader takes from the root alone.
    assert (wrapped["$schema"], wrapped["$id"]) == (given["$schema"], given["$id"])


async def test_a_field_that_has_the_name_of_a_keyword_is_a_field(asked: Asked) -> None:
    class Odd(BaseModel):
        minimum: str
        ref: str = Field(alias="$ref")

    fields = at(await asked.sent(Odd), "properties")
    assert isinstance(fields, dict)
    assert list(fields) == ["minimum", "$ref"]


async def test_a_bound_that_other_languages_do_not_hold_exactly_stays_here_and_does_not_travel(asked: Asked) -> None:
    class Bounded(BaseModel):
        wide: Annotated[int, Field(ge=0, le=2**63 - 1)]

    assert (await asked.sent(Bounded))["properties"] == {"wide": {"minimum": 0, "title": "Wide", "type": "integer"}}
    with pytest.raises(ResultValidationError, match=r"result\.wide"):
        await asked.read(Bounded, {"wide": 2**63})


async def test_a_whole_number_of_any_size_comes_back_exactly(asked: Asked) -> None:
    assert await asked.read({"type": "object"}, {"id": 12345678901234567890}) == {"id": 12345678901234567890}
    assert await asked.read(dict[str, int], {"id": 2**70}) == {"id": 2**70}


async def test_no_later_change_of_a_plain_schema_reaches_the_request(asked: Asked) -> None:
    given: dict[str, object] = {"type": "object", "properties": {"a": {"type": "string"}}}

    def changed(_: Received) -> Reply:
        given["properties"] = {}
        return Reply(202)

    # A function is offered before the Task leaves, which takes time.
    asked.platform.on("http-bridge", "POST", "/v1/hpke/agent/registration", changed)
    asked.sdk.tool(name="look", description="Look.", timeout=timedelta(seconds=1))(lambda: "")
    assert (await asked.sent(given))["properties"] == {"a": {"type": "string"}}


@pytest.mark.parametrize("word", ["text", "markdown"])
async def test_a_word_asks_for_a_form_of_text(asked: Asked, word: Literal["text", "markdown"]) -> None:
    task = await asked.sdk.ask("Work.", result=word)
    [request] = asked.platform.bodies(TASKS)
    assert isinstance(request, dict)
    assert request["response_format"] == word
    LiveTask(asked.platform, task.task_id).complete("# Offer")
    assert await task.result() == "# Offer"


async def test_data_that_is_read_without_its_type_is_given_as_json_text(asked: Asked) -> None:
    assert json.loads(str(await asked.read(None, {"units": 3}))) == {"units": 3}


@pytest.mark.parametrize(
    ("form", "kind", "words"),
    [
        ("pdf", ValueError, r'no word "pdf"\. It takes text, .*markdown'),
        ({}, TypeError, "does not say at its root what it accepts"),
        ({"supplier": "string"}, TypeError, "does not say at its root what it accepts"),
        ({"supplier": str}, TypeError, "is not JSON"),
        ({"type": "text"}, TypeError, "does not say at its root what it accepts"),
        ([str], TypeError, r'"result" takes a type, such as list\[str\]'),
        (Offer(supplier="Acme", units=3), TypeError, '"result" takes a type'),
        (Point(x=1), TypeError, '"result" takes a type'),
        (Offer.model_validate, TypeError, '"result" takes a type'),
        (True, TypeError, '"result" takes a type'),
        (pytest.MonkeyPatch, TypeError, "cannot be written as JSON Schema.*JSON can hold"),
        (list["Unknown"], TypeError, "is not fully defined"),  # noqa: F821  # ty: ignore[unresolved-reference] -- a name that nothing defines
    ],
)
def test_what_is_no_form_of_a_result_is_refused_with_what_to_give(
    form: object, kind: type[Exception], words: str
) -> None:
    with pytest.raises(kind, match=words) as caught:
        create_sdk().open_task(TASK, result=form)  # ty: ignore[invalid-type-form] -- the fault itself
    assert "Acme" not in str(caught.value)


async def test_a_wrong_result_names_its_fields_and_never_its_values(asked: Asked) -> None:
    class Report(BaseModel):
        offers: list[Offer]
        by_city: dict[str, int]
        note: str

        @field_validator("note")
        @classmethod
        def short(cls, note: str) -> str:
            raise ValueError(f"{note} is not a note")

    data = {
        "offers": [{"supplier": "Acme", "units": 3}, {"supplier": "Globex", "units": "a secret"}],
        "by_city": {"a secret city": "a secret"},
        "note": "a secret",
    }
    with pytest.raises(ResultValidationError) as caught:
        await asked.read(Report, data)
    error = caught.value
    assert str(error) == (
        "The result of the Task order-1042 does not have the type that was asked for: "
        'result.offers[1].units, result.by_city, result.note. "issues" says how, and "result" keeps it.'
    )
    assert [issue.path for issue in error.issues] == [
        ("offers", 1, "units"),
        ("by_city", "a secret city"),
        ("note",),
    ]
    assert (error.result, error.task_id, error.retryable) == (data, TASK, False)
    assert error.__context__ is None


async def test_an_error_names_some_of_many_wrong_places_and_keeps_all(asked: Asked) -> None:
    with pytest.raises(ResultValidationError) as caught:
        await asked.read(list[int], {"value": ["a secret"] * 100})
    assert "result[0], result[1]" in str(caught.value)
    assert ", …. " in str(caught.value)
    assert "result[99]" not in str(caught.value)
    assert len(caught.value.issues) == 100


async def test_a_page_gets_a_result_written_with_its_type(asked: Asked) -> None:
    class Slot(BaseModel):
        day: date
        units: StrictInt = Field(alias="Units")

    LiveTask(asked.platform, TASK).complete(None, {"value": [{"day": "2026-12-28", "Units": 3}]})
    _, result, _ = [block async for block in asked.sdk.open_task(TASK, result=list[Slot]).to_sse().body]
    assert result == b'data: [{"day":"2026-12-28","Units":3}]\n\n'
