"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Union

from pydantic import BaseModel, ConfigDict, Field, GetJsonSchemaHandler, StrictFloat
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema
from typing_extensions import TypeAliasType

__all__: list[str] = [
    "Capability",
    "CapabilityComparison",
    "CapabilityQualification",
    "CapabilityScore",
    "GeneralCapabilityComparison",
    "GeneralCapabilityScore",
    "TaskCapabilityScore",
]


class Capability(str, Enum):
    """Work capacity that a Task requires of whoever executes it."""

    problem_solving = "problem_solving"
    math = "math"
    code = "code"
    agentic = "agentic"
    long_context = "long_context"
    finance = "finance"
    cyber_defensive = "cyber_defensive"
    cyber_offensive = "cyber_offensive"
    medical = "medical"
    legal = "legal"

    @property
    def display_title(self) -> str:
        return {
            Capability.problem_solving: "Problem solving",
            Capability.math: "Math",
            Capability.code: "Code",
            Capability.agentic: "Agentic",
            Capability.long_context: "Long context",
            Capability.finance: "Finance",
            Capability.cyber_defensive: "Defensive security",
            Capability.cyber_offensive: "Offensive security",
            Capability.medical: "Medical",
            Capability.legal: "Legal",
        }[self]

    @property
    def description(self) -> str:
        return {
            Capability.problem_solving: "Deriving conclusions through several logical or scientific steps.",
            Capability.math: "Mathematical problem solving and formal proofs.",
            Capability.code: "Generating, inspecting, modifying, debugging, or migrating software.",
            Capability.agentic: "Completing multiple steps with available Tools and feedback.",
            Capability.long_context: "Retrieving and combining details across very long documents or message histories.",
            Capability.finance: "Financial analysis, modeling, and banking workflows.",
            Capability.cyber_defensive: "Reproducing and remediating software vulnerabilities.",
            Capability.cyber_offensive: "Assessing whether a vulnerability can be exploited within an authorized scope.",
            Capability.medical: "Medical work, such as clinical documentation.",
            Capability.legal: "Legal analysis and reviewable legal documents.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "Capability",
            "type": "string",
            "oneOf": [
                {
                    "const": "problem_solving",
                    "title": "Problem solving",
                    "description": "Deriving conclusions through several logical or scientific steps.",
                },
                {"const": "math", "title": "Math", "description": "Mathematical problem solving and formal proofs."},
                {
                    "const": "code",
                    "title": "Code",
                    "description": "Generating, inspecting, modifying, debugging, or migrating software.",
                },
                {
                    "const": "agentic",
                    "title": "Agentic",
                    "description": "Completing multiple steps with available Tools and feedback.",
                },
                {
                    "const": "long_context",
                    "title": "Long context",
                    "description": "Retrieving and combining details across very long documents or message histories.",
                },
                {
                    "const": "finance",
                    "title": "Finance",
                    "description": "Financial analysis, modeling, and banking workflows.",
                },
                {
                    "const": "cyber_defensive",
                    "title": "Defensive security",
                    "description": "Reproducing and remediating software vulnerabilities.",
                },
                {
                    "const": "cyber_offensive",
                    "title": "Offensive security",
                    "description": "Assessing whether a vulnerability can be exploited within an authorized scope.",
                },
                {
                    "const": "medical",
                    "title": "Medical",
                    "description": "Medical work, such as clinical documentation.",
                },
                {"const": "legal", "title": "Legal", "description": "Legal analysis and reviewable legal documents."},
            ],
            "description": "Work capacity that a Task requires of whoever executes it.",
            "examples": ["code", "problem_solving", "long_context"],
        }


class GeneralCapabilityComparison(str, Enum):
    general = "general"

    @property
    def display_title(self) -> str:
        return {GeneralCapabilityComparison.general: "General"}[self]

    @property
    def description(self) -> str:
        return {
            GeneralCapabilityComparison.general: "Broad language and knowledge work without one dominant specialization."
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "GeneralCapabilityComparison",
            "type": "string",
            "oneOf": [
                {
                    "const": "general",
                    "title": "General",
                    "description": "Broad language and knowledge work without one dominant specialization.",
                }
            ],
        }


CapabilityComparison = TypeAliasType(
    "CapabilityComparison",
    Annotated[Union[Capability, GeneralCapabilityComparison], Field(title="CapabilityComparison")],
)


class CapabilityQualification(str, Enum):
    """Whether a Model Route has a task capability, compared with the other enabled routes."""

    yes = "yes"
    undetermined = "undetermined"
    no = "no"

    @property
    def display_title(self) -> str:
        return {
            CapabilityQualification.yes: "Yes",
            CapabilityQualification.undetermined: "Undetermined",
            CapabilityQualification.no: "No",
        }[self]

    @property
    def description(self) -> str:
        return {
            CapabilityQualification.yes: "The route has this capability compared with the other enabled routes. When a Task requires the capability, routing prefers this route.",
            CapabilityQualification.undetermined: "Duale AI cannot yet tell whether the route has this capability from the Benchmarks results in your pool. Enter the published Benchmarks results you have for your routes.",
            CapabilityQualification.no: "The route does not have this capability compared with the other enabled routes, or its strength for this capability is unknown.",
        }[self]

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "CapabilityQualification",
            "type": "string",
            "oneOf": [
                {
                    "const": "yes",
                    "title": "Yes",
                    "description": "The route has this capability compared with the other enabled routes. When a Task requires the capability, routing prefers this route.",
                },
                {
                    "const": "undetermined",
                    "title": "Undetermined",
                    "description": "Duale AI cannot yet tell whether the route has this capability from the Benchmarks results in your pool. Enter the published Benchmarks results you have for your routes.",
                },
                {
                    "const": "no",
                    "title": "No",
                    "description": "The route does not have this capability compared with the other enabled routes, or its strength for this capability is unknown.",
                },
            ],
            "description": "Whether a Model Route has a task capability, compared with the other enabled routes.",
        }


class GeneralCapabilityScore(BaseModel):
    """A route's general strength compared with the complete enabled model pool."""

    model_config = ConfigDict(extra="forbid", title="GeneralCapabilityScore", json_schema_extra=None)
    capability: Annotated[
        GeneralCapabilityComparison, Field(description="`general`, which summarizes overall capability.")
    ]
    strength: Annotated[
        Union[
            Annotated[
                StrictFloat, Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False), Field(ge=0, le=100)
            ],
            None,
        ],
        Field(
            description="Strength for this capability compared with the other enabled routes, from 0 for the weakest to 100 for the strongest. Null when the route cannot be compared for this capability. The value changes when the enabled routes change."
        ),
    ]
    qualification: Annotated[
        None, Field(description="Null because `general` is a comparison scope that a request cannot require.")
    ]


class TaskCapabilityScore(BaseModel):
    """A route's strength and qualification for a task capability compared with the complete enabled model pool."""

    model_config = ConfigDict(extra="forbid", title="TaskCapabilityScore", json_schema_extra=None)
    capability: Annotated[Capability, Field(description="Task capability described by this score.")]
    strength: Annotated[
        Union[
            Annotated[
                StrictFloat, Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False), Field(ge=0, le=100)
            ],
            None,
        ],
        Field(
            description="Strength for this capability compared with the other enabled routes, from 0 for the weakest to 100 for the strongest. Null when the route cannot be compared for this capability. The value changes when the enabled routes change."
        ),
    ]
    qualification: Annotated[
        CapabilityQualification,
        Field(description="Whether the route has this capability compared with the other enabled routes."),
    ]


CapabilityScore = TypeAliasType(
    "CapabilityScore",
    Annotated[
        Union[GeneralCapabilityScore, TaskCapabilityScore],
        Field(
            title="CapabilityScore",
            description="A Model Route's strength and qualification for one capability, compared with the other enabled routes.",
        ),
    ],
)
