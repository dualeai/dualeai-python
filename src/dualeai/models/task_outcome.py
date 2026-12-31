"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from re import fullmatch
from typing import Annotated, Union

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, GetJsonSchemaHandler, StrictInt
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema
from typing_extensions import TypeAliasType

from dualeai.models import public_error_code as public_error_code_module

__all__: list[str] = ["TaskOutcome", "TaskStartedAt", "TaskStatus"]


def _validate_date_time_1(value: object) -> object:
    if not isinstance(value, str):
        if not isinstance(value, datetime):
            raise ValueError("date-time input must be an RFC 3339 string or a datetime")
        return value
    if fullmatch("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d+)?(?:Z|[+-]\\d{2}:\\d{2})", value) is None:
        raise ValueError("string is not a canonical date-time")
    return value


TaskStartedAt = TypeAliasType(
    "TaskStartedAt",
    Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(
            description="Time when a Task started. A Task ID can be reused after the earlier Task expires, so the Task ID and this time together name one Task. To read that Task, send this time exactly as an earlier answer gave it."
        ),
    ],
)


class TaskStatus(StrEnum):
    """The status of a Task. A status added later names only a Task that is not over."""

    running = "running"
    completed = "completed"
    stopped = "stopped"
    failed = "failed"
    outcome_not_recorded = "outcome_not_recorded"

    @property
    def display_title(self) -> str:
        return {
            TaskStatus.running: "Running",
            TaskStatus.completed: "Completed",
            TaskStatus.stopped: "Stopped",
            TaskStatus.failed: "Failed",
            TaskStatus.outcome_not_recorded: "Outcome not recorded",
        }[self]

    @property
    def description(self) -> str:
        return {
            TaskStatus.running: "The Task has started, and its end is not recorded yet.",
            TaskStatus.completed: "The Task gave its answer.",
            TaskStatus.stopped: "The Task was stopped before it gave an answer.",
            TaskStatus.failed: "The Task ended without an answer, or was refused before it started.",
            TaskStatus.outcome_not_recorded: "The Task is over, and how it ended is not recorded.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "TaskStatus",
            "type": "string",
            "oneOf": [
                {
                    "const": "running",
                    "title": "Running",
                    "description": "The Task has started, and its end is not recorded yet.",
                },
                {"const": "completed", "title": "Completed", "description": "The Task gave its answer."},
                {
                    "const": "stopped",
                    "title": "Stopped",
                    "description": "The Task was stopped before it gave an answer.",
                },
                {
                    "const": "failed",
                    "title": "Failed",
                    "description": "The Task ended without an answer, or was refused before it started.",
                },
                {
                    "const": "outcome_not_recorded",
                    "title": "Outcome not recorded",
                    "description": "The Task is over, and how it ended is not recorded.",
                },
            ],
            "description": "The status of a Task. A status added later names only a Task that is not over.",
        }


class TaskOutcome(BaseModel):
    """The status of a Task, why it failed, and its times."""

    model_config = ConfigDict(extra="forbid", title="TaskOutcome", json_schema_extra=None)
    status: TaskStatus
    public_error_code: Annotated[
        Union[public_error_code_module.PublicErrorCode, None],
        Field(description="Reason the Task failed. Null for any other status, and when no reason is recorded."),
    ]
    started_at: Annotated[
        Union[TaskStartedAt, None],
        Field(description="Time when the Task started. Null when the Task was refused before it started."),
    ]
    ended_at: Annotated[
        Union[Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)], None],
        Field(
            description="Time when the Task ended or was refused. Null while the Task runs, and when its end is not recorded."
        ),
    ]
    task_time_seconds: Annotated[
        Union[Annotated[StrictInt, Field(ge=-9007199254740991, le=9007199254740991), Field(ge=0)], None],
        Field(
            description="Task time in whole seconds, from the start of the Task to its end. While the Task runs, it is the time so far. Null when the Task never started, or when its end is not recorded."
        ),
    ]
    observed_at: Annotated[
        Annotated[AwareDatetime, BeforeValidator(_validate_date_time_1)],
        Field(description="Time this outcome was read."),
    ]
