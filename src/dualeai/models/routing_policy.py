"""Auto-generated Pydantic models from the resolved schema compiler graph. Do not edit manually."""

from __future__ import annotations

from typing import Annotated, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictFloat
from pydantic.json_schema import SkipJsonSchema

from dualeai.models import capability as capability_module

__all__: list[str] = ["RoutingPolicy"]


def _reject_explicit_null(value: object) -> object:
    if value is None:
        raise ValueError("explicit null is not allowed; omit the field instead")
    return value


class RoutingPolicy(BaseModel):
    """Preferences for one Task that guide the choice among eligible Model Routes. A Model Route connects Duale AI to one model at a provider, with its endpoint, credential, and prices. These preferences never make a route eligible or ineligible."""

    model_config = ConfigDict(
        extra="forbid",
        title="RoutingPolicy",
        json_schema_extra={
            "examples": [
                {"target_accuracy": 0.9},
                {
                    "target_accuracy": 0.85,
                    "cost_sensitivity": 0.2,
                    "speed_preference": 0.7,
                    "required_capabilities": ["code", "long_context"],
                },
                {
                    "target_accuracy": 0.95,
                    "cost_sensitivity": 0.9,
                    "required_capabilities": ["problem_solving", "long_context"],
                    "preferred_capabilities": ["agentic", "long_context"],
                },
            ]
        },
    )
    target_accuracy: Annotated[
        Union[
            Annotated[
                StrictFloat,
                Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False),
                Field(ge=0.0, le=1.0),
            ],
            None,
        ],
        Field(
            description="Desired emphasis on differences in model capability. Values toward 1.0 increasingly favor the most capable models. 0.0 lowers the emphasis that Duale AI applies on its own. Use higher values when mistakes carry greater business cost. When omitted or null, Duale AI applies its own emphasis. On a continuation, omitting it keeps the parent's value, and null clears it.",
            examples=[0.7, 0.85, 0.95, 1.0, None],
            json_schema_extra={"default": None},
        ),
    ] = None
    target_permissiveness: Annotated[
        Union[
            Annotated[
                StrictFloat,
                Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False),
                Field(ge=0.0, le=1.0),
            ],
            None,
        ],
        Field(
            description="Desired willingness to answer sensitive but allowed requests. 0.0 favors models that more often withhold or qualify answers. 0.5 balances withholding and directness. 1.0 favors direct engagement. When omitted or null, no permissiveness preference applies. On a continuation, omitting it keeps the parent's value, and null clears it.",
            examples=[0.2, 0.5, 0.8, None],
            json_schema_extra={"default": None},
        ),
    ] = None
    cost_sensitivity: Annotated[
        Union[
            Annotated[
                StrictFloat,
                Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False),
                Field(ge=0.0, le=1.0),
            ],
            None,
        ],
        Field(
            description="Importance of a lower estimated request cost. 0.0 and null add no preference between model prices. Values toward 1.0 increasingly favor cheaper routes, and they can trade model capability for a large price reduction. When omitted on a new Task, a light preference for lower model prices applies. On a continuation, omitting it keeps the parent's value, and null clears it.",
            examples=[0.0, 0.2, 0.5, 0.8, 1.0, None],
            json_schema_extra={"default": None},
        ),
    ] = None
    speed_preference: Annotated[
        Union[
            Annotated[
                StrictFloat,
                Field(ge=-9007199254740991, le=9007199254740991, allow_inf_nan=False),
                Field(ge=0.0, le=1.0),
            ],
            None,
        ],
        Field(
            description="Desired emphasis on faster responses. Values toward 1.0 increasingly favor faster routes. 0.0 lowers the emphasis on speed that Duale AI applies on its own. When omitted or null, Duale AI applies its own balance. On a continuation, omitting it keeps the parent's value, and null clears it.",
            examples=[0.2, 0.5, 0.7, 0.9, None],
            json_schema_extra={"default": None},
        ),
    ] = None
    required_capabilities: Annotated[
        Union[Annotated[list[capability_module.Capability], Field(strict=True)], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Work capacities that the Task requires of whoever executes it. Routing prefers routes that have every listed capability. When no route that can take the request has all of them, the Task runs on the closest match. When omitted, no capability is required. On a continuation, omitting it keeps the parent's list, and an empty list clears it.",
            json_schema_extra={"default": []},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
    preferred_capabilities: Annotated[
        Union[Annotated[list[capability_module.Capability], Field(strict=True)], SkipJsonSchema[None]],
        BeforeValidator(_reject_explicit_null),
        Field(
            description="Work capacities that would help the Task. The stronger a route is for one of them, compared with the other routes that can take the request, the more routing prefers it. No route is excluded. When omitted, no capability is preferred. On a continuation, omitting it keeps the parent's list, and an empty list clears it.",
            json_schema_extra={"default": []},
        ),
    ] = Field(default_factory=lambda: None, validate_default=False, exclude_if=lambda value: value is None)
