"""Auto-generated Pydantic models from the resolved schema compiler graph. Do not edit manually."""

from __future__ import annotations

from typing import Annotated, Union

from pydantic import BaseModel, ConfigDict, Field, StrictStr

__all__: list[str] = ["ProblemError"]


class ProblemError(BaseModel):
    """One entry of `ProblemDetails.errors[]`, with guidance for AI agents."""

    model_config = ConfigDict(extra="forbid", title="ProblemError", json_schema_extra=None)
    message: Annotated[Annotated[StrictStr, Field(max_length=1000)], Field(description="Human-readable error message.")]
    details: Annotated[
        Annotated[StrictStr, Field(max_length=4000)], Field(description="Technical explanation of the error.")
    ]
    field: Annotated[
        Union[StrictStr, None],
        Field(
            description="Path of the invalid field in a validation error, for example 'body.email'.",
            json_schema_extra={"default": None},
        ),
    ] = None
    ai_hints: Annotated[
        Union[Annotated[StrictStr, Field(max_length=2000)], None],
        Field(description="Guidance that helps an AI agent resolve the error.", json_schema_extra={"default": None}),
    ] = None
