"""Tests for structured output (res=MyModel) feature.

Bridge cases inject a ``BridgeTaskCompletedResponse`` carrying a ``BridgeTaskResult``
through ``MockHTTPTransport``, exercising ``events_client.run_task`` callback
dispatch and ``_extract_result`` validation. Schema export and cache tests call
``_generate_json_schema_cached`` directly.
"""

import pytest
from pydantic import BaseModel, Field

from dualeai import DualeAISDK
from dualeai.exceptions import ValidationError
from dualeai.models.capability import Capability
from dualeai.orchestrator import ask
from dualeai.response import AgentResponse
from dualeai.sdk import _generate_json_schema_cached
from tests.helpers.lifecycle import inject_llm_completion
from tests.mocks.mock_http import MockHTTPTransport, require_mock_http_transport


# Test Models for Validation
class SimpleModel(BaseModel):
    """Simple test model with basic fields."""

    name: str
    age: int
    active: bool = True


class NestedAddress(BaseModel):
    """Nested address model."""

    street: str
    city: str
    zipcode: str


class ComplexUser(BaseModel):
    """Complex model with nested structures."""

    id: str
    name: str
    email: str
    address: NestedAddress
    tags: list[str] = Field(default_factory=list)


@pytest.mark.unit
class TestUnitStructuredOutput:
    """Test structured output validation with REAL SDK (minimal mocking)."""

    async def test_ask_with_pydantic_model_type(self, minimal_mock_sdk: DualeAISDK) -> None:
        """Test ask() with res=PydanticModel sets expected_type."""
        response = await ask(
            instruction="Extract user data",
            res=SimpleModel,
            sdk=minimal_mock_sdk,
        )

        # Verify expected_type is set correctly
        assert isinstance(response, AgentResponse)
        assert response.expected_type is SimpleModel
        assert response.task_id is not None  # Real UUID from SDK

        # Verify the spawned task is tracked in the inflight dict
        assert response.task_id in minimal_mock_sdk._inflight_tasks

        # Verify HTTP request was made (network boundary)
        assert len(require_mock_http_transport(minimal_mock_sdk).get_requests()) > 0

    def test_json_schema_generation_for_model(self) -> None:
        """Test SDK generates JSON schema from Pydantic model."""
        schema = _generate_json_schema_cached(SimpleModel)

        # Hand-written expected schema (not derived by calling
        # model_json_schema() here) so a change to the SDK's Pydantic branch
        # in _generate_json_schema_cached (e.g. stripping $defs, forcing
        # additionalProperties: false) is caught instead of trivially
        # matching by construction.
        assert schema == {
            "title": "SimpleModel",
            "description": "Simple test model with basic fields.",
            "type": "object",
            "properties": {
                "name": {"title": "Name", "type": "string"},
                "age": {"title": "Age", "type": "integer"},
                "active": {"title": "Active", "type": "boolean", "default": True},
            },
            "required": ["name", "age"],
        }

    def test_json_schema_for_nested_model(self) -> None:
        """Test JSON schema generation for nested models."""
        schema = _generate_json_schema_cached(ComplexUser)

        # Hand-written expected schema — pins Pydantic's standard $ref/$defs
        # nested-model shape so a change to the SDK's Pydantic branch is caught,
        # not just re-derived from calling model_json_schema() in the test.
        assert schema == {
            "title": "ComplexUser",
            "description": "Complex model with nested structures.",
            "type": "object",
            "$defs": {
                "NestedAddress": {
                    "title": "NestedAddress",
                    "description": "Nested address model.",
                    "type": "object",
                    "properties": {
                        "street": {"title": "Street", "type": "string"},
                        "city": {"title": "City", "type": "string"},
                        "zipcode": {"title": "Zipcode", "type": "string"},
                    },
                    "required": ["street", "city", "zipcode"],
                }
            },
            "properties": {
                "id": {"title": "Id", "type": "string"},
                "name": {"title": "Name", "type": "string"},
                "email": {"title": "Email", "type": "string"},
                "address": {"$ref": "#/$defs/NestedAddress"},
                "tags": {"title": "Tags", "type": "array", "items": {"type": "string"}},
            },
            "required": ["id", "name", "email", "address"],
        }

    def test_json_schema_preserves_documented_nullable_choices(self) -> None:
        """Response exports retain generated choice text and explicit nullability."""

        class CapabilityResponse(BaseModel):
            capability: Capability | None

        schema = _generate_json_schema_cached(CapabilityResponse)
        assert schema["properties"] == {"capability": {"anyOf": [{"$ref": "#/$defs/Capability"}, {"type": "null"}]}}
        assert schema["required"] == ["capability"]
        definitions = schema["$defs"]
        assert isinstance(definitions, dict)
        capability = definitions["Capability"]
        assert isinstance(capability, dict)
        choices = capability["oneOf"]
        assert isinstance(choices, list)
        assert {
            "const": "math",
            "title": "Math",
            "description": "Mathematical problem solving and formal proofs.",
        } in choices

    async def test_validation_error_includes_context(
        self, minimal_mock_sdk: DualeAISDK, mock_transport: MockHTTPTransport
    ) -> None:
        """ValidationError carries the expected_type in its context."""
        invalid_data = {"name": 123, "age": "wrong"}
        task_id = "test-error-context"
        inject_llm_completion(mock_transport, task_id, validated_data=invalid_data)

        response = await ask(
            instruction="Get user",
            res=SimpleModel,
            task_id=task_id,
            sdk=minimal_mock_sdk,
        )

        with pytest.raises(ValidationError) as exc_info:
            await response.model()

        error = exc_info.value
        error_str = str(error)

        assert "SimpleModel" in error_str
        assert error.context is not None
        assert error.context.expected_type == "SimpleModel"

    def test_json_schema_cached_for_performance(self) -> None:
        """``_generate_json_schema_cached`` honours the lru_cache."""
        _generate_json_schema_cached.cache_clear()

        schema1 = _generate_json_schema_cached(SimpleModel)
        cache_info1 = _generate_json_schema_cached.cache_info()

        schema2 = _generate_json_schema_cached(SimpleModel)
        cache_info2 = _generate_json_schema_cached.cache_info()

        assert schema1 == schema2
        assert cache_info2.hits > cache_info1.hits
