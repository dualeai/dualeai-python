"""Auto-generated Pydantic models. Do not edit manually."""

from __future__ import annotations

from enum import StrEnum

from pydantic import GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

__all__: list[str] = ["PriorityClass"]


class PriorityClass(StrEnum):
    """Scheduling class of a Task. `fast` waits less than `standard` for the same work."""

    standard = "standard"
    fast = "fast"

    @staticmethod
    def __get_pydantic_json_schema__(_schema: CoreSchema, _handler: GetJsonSchemaHandler) -> JsonSchemaValue:
        return {
            "title": "PriorityClass",
            "type": "string",
            "enum": ["standard", "fast"],
            "description": "Scheduling class of a Task. `fast` waits less than `standard` for the same work.",
        }
