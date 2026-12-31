"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Literal, Union

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    GetJsonSchemaHandler,
    StrictFloat,
    StrictInt,
    StrictStr,
    Tag,
)
from pydantic.json_schema import JsonSchemaValue, SkipJsonSchema
from pydantic_core import CoreSchema, PydanticKnownError
from typing_extensions import TypeAliasType

from dualeai.models import agent_id as agent_id_module
from dualeai.models import currency as currency_module
from dualeai.models import executor_id as executor_id_module
from dualeai.models import task_id as task_id_module
from dualeai.models import task_outcome as task_outcome_module

__all__: list[str] = [
    "ExecutorLLMCostEntry",
    "ExecutorLLMCostFound",
    "ExecutorLLMCostNotFound",
    "ExecutorListLLMCostQueryRequest",
    "ExecutorListLLMCostResponse",
    "LLMCostByCategory",
    "LLMCostCategory",
    "TaskCostByCurrency",
    "TaskLLMCostEntry",
    "TaskLLMCostForbidden",
    "TaskLLMCostFound",
    "TaskLLMCostNotFound",
    "TaskLLMCostsQueryRequest",
    "TaskLLMCostsResponse",
    "TaskLLMUsage",
    "TaskListLLMCostQueryRequest",
    "TaskListLLMCostResponse",
    "TaskModelUsage",
    "TaskRef",
]


def _reject_explicit_null(value: object) -> object:
    if value is None:
        raise ValueError("explicit null is not allowed; omit the field instead")
    return value


def _validate_union_member_1(value: object) -> object:
    if isinstance(value, TaskListLLMCostResponse):
        return "TaskListLLMCostResponse"
    if isinstance(value, ExecutorListLLMCostResponse):
        return "ExecutorListLLMCostResponse"
    if not isinstance(value, Mapping):
        return None
    tags = [
        tag
        for tag, fields in {
            "TaskListLLMCostResponse": ["tasks"],
            "ExecutorListLLMCostResponse": ["executors", "combined"],
        }.items()
        if not value.keys().isdisjoint(fields)
    ]
    return tags[0] if len(tags) == 1 else None


def _validate_union_object_2(value: object) -> object:
    if isinstance(value, (Mapping, TaskListLLMCostResponse, ExecutorListLLMCostResponse)):
        return value
    raise PydanticKnownError("dict_type")


def _validate_union_member_3(value: object) -> object:
    if isinstance(value, TaskListLLMCostQueryRequest):
        return "TaskListLLMCostQueryRequest"
    if isinstance(value, ExecutorListLLMCostQueryRequest):
        return "ExecutorListLLMCostQueryRequest"
    if not isinstance(value, Mapping):
        return None
    tags = [
        tag
        for tag, fields in {
            "TaskListLLMCostQueryRequest": ["tasks"],
            "ExecutorListLLMCostQueryRequest": ["task", "executor_ids"],
        }.items()
        if not value.keys().isdisjoint(fields)
    ]
    return tags[0] if len(tags) == 1 else None


def _validate_union_object_4(value: object) -> object:
    if isinstance(value, (Mapping, TaskListLLMCostQueryRequest, ExecutorListLLMCostQueryRequest)):
        return value
    raise PydanticKnownError("dict_type")


class TaskRef(BaseModel):
    """Names one Task of an Agent Identity."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    agent_id: Annotated[agent_id_module.AgentId, Field(description="Agent Identity of the Task.")]
    task_id: task_id_module.TaskId
    started_at: Annotated[
        Union[task_outcome_module.TaskStartedAt, SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Start of the Task to read, exactly as an earlier answer gave it. Omit it to read the newest Task with this Task ID."
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)


class TaskLLMCostForbidden(BaseModel):
    """You cannot read this Task."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    result: Literal["forbidden"]
    task: Annotated[TaskRef, Field(description="The Task of the request that this entry answers.")]


class LLMCostCategory(StrEnum):
    """The part of an Agent Identity's activity: Work, Memory or Safety."""

    work = "work"
    memory = "memory"
    safety = "safety"

    @property
    def display_title(self) -> str:
        return {LLMCostCategory.work: "Work", LLMCostCategory.memory: "Memory", LLMCostCategory.safety: "Safety"}[self]

    @property
    def description(self) -> str:
        return {
            LLMCostCategory.work: "Carrying out the Agent Identity's Tasks, including the estimate of the Effect of each Tool Call in the Work category.",
            LLMCostCategory.memory: "The Agent Identity's memory: learning from its Tasks and bringing what it learned into them, including the safety checks on that memory and the estimate of the Effect of each Tool Call in the Memory category.",
            LLMCostCategory.safety: "The safety checks of the Agent Identity's Tasks. A check that uses none of your Model Routes carries no model cost.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "LLMCostCategory",
            "type": "string",
            "oneOf": [
                {
                    "const": "work",
                    "title": "Work",
                    "description": "Carrying out the Agent Identity's Tasks, including the estimate of the Effect of each Tool Call in the Work category.",
                },
                {
                    "const": "memory",
                    "title": "Memory",
                    "description": "The Agent Identity's memory: learning from its Tasks and bringing what it learned into them, including the safety checks on that memory and the estimate of the Effect of each Tool Call in the Memory category.",
                },
                {
                    "const": "safety",
                    "title": "Safety",
                    "description": "The safety checks of the Agent Identity's Tasks. A check that uses none of your Model Routes carries no model cost.",
                },
            ],
            "description": "The part of an Agent Identity's activity: Work, Memory or Safety.",
        }


class LLMCostByCategory(BaseModel):
    """Model cost and tokens of one category, in the currency of the entry that holds it."""

    model_config = ConfigDict(extra="forbid", title="LLMCostByCategory", json_schema_extra=None)
    category: LLMCostCategory
    total_cost: Annotated[
        Annotated[StrictFloat, Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False), Field(ge=0)],
        Field(description="Cost of the category's priced model calls."),
    ]
    total_tokens: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(description="Input and output tokens of the category's priced model calls."),
    ]


class TaskCostByCurrency(BaseModel):
    """Cost of priced model calls in one currency. The amount is never converted."""

    model_config = ConfigDict(extra="forbid", title="TaskCostByCurrency", json_schema_extra=None)
    currency: currency_module.Currency
    total_cost: Annotated[
        Annotated[StrictFloat, Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False), Field(ge=0)],
        Field(description="Cost of the priced model calls in this currency."),
    ]
    categories: Annotated[
        Annotated[list[LLMCostByCategory], Field(strict=True)],
        Field(
            description="The cost per category, in this currency. Each category appears once, in the order Work, Memory, Safety."
        ),
    ]


class TaskLLMCostFound(BaseModel):
    """The LLM cost of a Task."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    result: Literal["found"]
    task: Annotated[TaskRef, Field(description="The Task of the request that this entry answers.")]
    cost_by_currency: Annotated[
        Annotated[list[TaskCostByCurrency], Field(strict=True)],
        Field(
            description="Cost of the priced model calls, at the prices of the Model Routes used. It holds one entry per currency, in alphabetical order of currency code. Amounts in different currencies are never added together or converted. Empty when no priced model call is recorded, which does not mean that the work was free. These are not invoiced amounts. The cost can still grow after the Task ends, while the Agent Identity's memory learns from the Task."
        ),
    ]


class TaskLLMCostNotFound(BaseModel):
    """No Task that started is recorded under these identifiers."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    result: Literal["not_found"]
    task: Annotated[TaskRef, Field(description="The Task of the request that this entry answers.")]


TaskLLMCostEntry = TypeAliasType(
    "TaskLLMCostEntry",
    Annotated[
        Annotated[Union[TaskLLMCostFound, TaskLLMCostNotFound, TaskLLMCostForbidden], Field(discriminator="result")],
        Field(description="The answer for one Task of the request."),
    ],
)


class TaskListLLMCostResponse(BaseModel):
    """The LLM cost of each Task of the request."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    tasks: Annotated[
        Annotated[list[TaskLLMCostEntry], Field(strict=True)],
        Field(description="One entry for each Task of the request, in the same order."),
    ]


class TaskModelUsage(BaseModel):
    """Priced model calls for one model and provider."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    model: StrictStr
    provider: StrictStr
    calls: Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)]


class TaskLLMUsage(BaseModel):
    """Cost, tokens and models of the priced model calls of some work."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    cost_by_currency: Annotated[
        Annotated[list[TaskCostByCurrency], Field(strict=True)],
        Field(
            description="Cost of the priced model calls, at the prices of the Model Routes used. It holds one entry per currency, in alphabetical order of currency code. Amounts in different currencies are never added together or converted. Empty when no priced model call is recorded, which does not mean that the work was free. These are not invoiced amounts."
        ),
    ]
    input_tokens: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(description="Input tokens of the priced model calls."),
    ]
    output_tokens: Annotated[
        Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)],
        Field(description="Output tokens of the priced model calls."),
    ]
    models: Annotated[list[TaskModelUsage], Field(strict=True)]


class ExecutorLLMCostFound(BaseModel):
    """The LLM cost of an Executor."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    result: Literal["found"]
    executor_id: executor_id_module.ExecutorId
    own: Annotated[TaskLLMUsage, Field(description="The Executor's own work, without the work that it delegated.")]
    combined: Annotated[
        TaskLLMUsage,
        Field(description="The Executor's own work and the work that it delegated, directly or through others."),
    ]


class ExecutorLLMCostNotFound(BaseModel):
    """The Task has no such Executor."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    result: Literal["not_found"]
    executor_id: executor_id_module.ExecutorId


ExecutorLLMCostEntry = TypeAliasType(
    "ExecutorLLMCostEntry",
    Annotated[
        Annotated[Union[ExecutorLLMCostFound, ExecutorLLMCostNotFound], Field(discriminator="result")],
        Field(description="The answer for one Executor of the request."),
    ],
)


class ExecutorListLLMCostResponse(BaseModel):
    """The LLM cost of each Executor of the request, and of all of them together."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    executors: Annotated[
        Annotated[list[ExecutorLLMCostEntry], Field(strict=True)],
        Field(description="One entry for each Executor of the request, in the same order."),
    ]
    combined: Annotated[
        TaskLLMUsage,
        Field(
            description="The work of all the Executors of the request and the work that they delegated, directly or through others. Each model call counts once, even when the request lists an Executor and another one that it delegated to."
        ),
    ]


TaskLLMCostsResponse = TypeAliasType(
    "TaskLLMCostsResponse",
    Annotated[
        Annotated[
            Union[
                Annotated[TaskListLLMCostResponse, Tag("TaskListLLMCostResponse")],
                Annotated[ExecutorListLLMCostResponse, Tag("ExecutorListLLMCostResponse")],
            ],
            Discriminator(
                _validate_union_member_1,
                custom_error_type="union_member_not_found",
                custom_error_message="Input should hold the fields of exactly one variant: tasks, or executors and combined",
            ),
            BeforeValidator(_validate_union_object_2),
        ],
        Field(
            title="TaskLLMCostsResponse",
            description="The LLM cost of each Task, or of each Executor, that the request lists.",
        ),
    ],
)


class ExecutorListLLMCostQueryRequest(BaseModel):
    """Read the LLM cost of each Executor of a list, all of one Task."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    task: Annotated[TaskRef, Field(description="The Task of the Executors.")]
    executor_ids: Annotated[
        Annotated[list[executor_id_module.ExecutorId], Field(strict=True)],
        Field(description="The Executors to read. List any number of Executors of this Task."),
    ]


class TaskListLLMCostQueryRequest(BaseModel):
    """Read the LLM cost of each Task of a list."""

    model_config = ConfigDict(extra="forbid", title=None, json_schema_extra=None)
    tasks: Annotated[
        Annotated[list[TaskRef], Field(strict=True)], Field(description="The Tasks to read. List any number of Tasks.")
    ]


TaskLLMCostsQueryRequest = TypeAliasType(
    "TaskLLMCostsQueryRequest",
    Annotated[
        Annotated[
            Union[
                Annotated[TaskListLLMCostQueryRequest, Tag("TaskListLLMCostQueryRequest")],
                Annotated[ExecutorListLLMCostQueryRequest, Tag("ExecutorListLLMCostQueryRequest")],
            ],
            Discriminator(
                _validate_union_member_3,
                custom_error_type="union_member_not_found",
                custom_error_message="Input should hold the fields of exactly one variant: tasks, or task and executor_ids",
            ),
            BeforeValidator(_validate_union_object_4),
        ],
        Field(description="Read the LLM cost of a list of Tasks, or of a list of Executors of one Task."),
    ],
)
