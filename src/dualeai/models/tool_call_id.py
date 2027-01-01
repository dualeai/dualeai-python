"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StrictStr
from typing_extensions import TypeAliasType

__all__: list[str] = ["ToolCallId"]
ToolCallId = TypeAliasType(
    "ToolCallId",
    Annotated[
        Annotated[StrictStr, Field(min_length=1, max_length=64, pattern="^[a-zA-Z0-9_-]+$")],
        Field(
            title="ToolCallId",
            description="Identifier of a Tool Call, which its Tool Result carries too. It has 1 to 64 ASCII letters, digits, underscores, or hyphens. It is not guaranteed unique, unless the field that holds it says so.",
            examples=["call-0001", "call-0002"],
        ),
    ],
)
