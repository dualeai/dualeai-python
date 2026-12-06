"""Auto-generated Pydantic models from the resolved schema compiler graph. Do not edit manually."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, StrictStr
from typing_extensions import TypeAliasType

__all__: list[str] = ["AgentId"]
AgentId = TypeAliasType(
    "AgentId",
    Annotated[
        Annotated[StrictStr, Field(min_length=3, max_length=50, pattern="^[a-zA-Z][a-zA-Z0-9_-]*$")],
        Field(
            title="AgentId",
            description="Public identifier of an Agent Identity, unique within one Tenant. An Agent Identity is the identity your application runs as.",
            examples=["agent-a", "agent-b"],
        ),
    ],
)
