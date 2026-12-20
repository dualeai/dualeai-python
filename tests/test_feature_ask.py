"""Tests for the ask() function.

Tests ask() orchestration with the real SDK and a transport boundary double.

Architecture:
- Uses minimal_mock_sdk fixture which creates REAL DualeAISDK
- Only HTTP transport is replaced (network boundary)
- REAL: submit_task, CloudEventsClient, circuit breaker, AgentResponse
"""

import asyncio
from uuid import UUID

import pytest
from pydantic import ValidationError

from dualeai import DualeAISDK
from dualeai.models.bridge import BridgeTaskCreateRequest
from dualeai.orchestrator import ask
from dualeai.response import AgentResponse
from tests.mocks.mock_http import require_mock_http_transport


@pytest.mark.unit
class TestUnitAskFunction:
    """Test ``ask()`` with only the HTTP transport boundary replaced."""

    async def test_ask_returns_agent_response(self, minimal_mock_sdk: DualeAISDK):
        """Test ask() returns AgentResponse with valid task_id."""
        response = await ask(
            objective="Extract invoice data",
            sdk=minimal_mock_sdk,
        )

        # Verify response type
        assert isinstance(response, AgentResponse)
        assert response.task_id is not None
        assert response.sdk is minimal_mock_sdk

        assert isinstance(response.task, asyncio.Task)
        assert not response.task.done()

        # Verify the transport received a Task call.
        assert len(require_mock_http_transport(minimal_mock_sdk).get_requests()) > 0

    # The published TaskObjective schema sets these bounds: non-empty, at most 100,000 characters, no NUL.
    @pytest.mark.parametrize(
        "objective",
        [
            pytest.param("", id="empty"),
            pytest.param("a" * 100_001, id="100001-characters"),
            pytest.param("before\x00after", id="nul"),
        ],
    )
    async def test_ask_refuses_an_objective_outside_the_public_rule_before_sending(
        self, minimal_mock_sdk: DualeAISDK, objective: str
    ):
        """ask() refuses an objective that breaks the public Task objective rule, and sends nothing."""
        transport = require_mock_http_transport(minimal_mock_sdk)
        with pytest.raises(ValidationError) as error:
            await ask(objective=objective, sdk=minimal_mock_sdk)
        assert [item["loc"] for item in error.value.errors()] == [("objective",)]
        assert transport.get_requests() == []

    @pytest.mark.parametrize(
        "objective",
        [
            pytest.param("Process document with OCR", id="text"),
            pytest.param("   ", id="whitespace"),
            pytest.param("a" * 100_000, id="100000-characters"),
        ],
    )
    async def test_ask_sends_an_objective_inside_the_public_rule_unchanged(
        self, minimal_mock_sdk: DualeAISDK, objective: str
    ):
        """ask() sends an objective inside the public Task objective rule unchanged, and applies no stricter rule.

        Whitespace-only text is non-empty, and 100,000 characters is the largest objective the rule admits.
        """
        await ask(objective=objective, sdk=minimal_mock_sdk)

        [record] = require_mock_http_transport(minimal_mock_sdk).get_requests()
        task_request = record["request"]
        assert isinstance(task_request, BridgeTaskCreateRequest)
        assert task_request.objective == objective

    async def test_ask_with_streaming_flag(self, minimal_mock_sdk: DualeAISDK):
        """Test ask() with streaming=True sets up streaming."""
        response = await ask(
            objective="Generate report",
            streaming=True,
            sdk=minimal_mock_sdk,
        )

        # Verify response has streaming enabled
        assert response.streaming is True

        # Verify the transport received a Task call.
        assert len(require_mock_http_transport(minimal_mock_sdk).get_requests()) > 0

    async def test_ask_task_id_uniqueness(self, minimal_mock_sdk: DualeAISDK):
        """Test ask() generates unique task IDs for each call."""
        # Create multiple tasks with the same SDK
        response1 = await ask(objective="Task 1", sdk=minimal_mock_sdk)
        response2 = await ask(objective="Task 2", sdk=minimal_mock_sdk)
        response3 = await ask(objective="Task 3", sdk=minimal_mock_sdk)

        # Verify all task IDs are unique client-generated UUIDs.
        task_ids = {response1.task_id, response2.task_id, response3.task_id}
        assert len(task_ids) == 3

    async def test_ask_task_id_names_the_submitted_task(self, minimal_mock_sdk: DualeAISDK):
        """A caller-selected ``task_id`` names the root Task on the response and in the submitted body."""
        response = await ask(objective="Summarize the report", task_id="task-root-0001", sdk=minimal_mock_sdk)

        record = require_mock_http_transport(minimal_mock_sdk).get_requests()[-1]
        assert isinstance(record["request"], BridgeTaskCreateRequest)
        assert record["request"].task_id == "task-root-0001"
        assert response.task_id == "task-root-0001"

    async def test_ask_without_task_id_names_the_task_by_a_new_uuid4(self, minimal_mock_sdk: DualeAISDK):
        """An omitted ``task_id`` names the root Task by a UUID4 that the SDK generates before submission."""
        response = await ask(objective="Summarize the report", sdk=minimal_mock_sdk)

        task_request = require_mock_http_transport(minimal_mock_sdk).get_requests()[-1]["request"]
        assert isinstance(task_request, BridgeTaskCreateRequest)
        assert UUID(response.task_id).version == 4
        assert task_request.task_id == response.task_id

    async def test_ask_streaming_false_by_default(self, minimal_mock_sdk: DualeAISDK):
        """Test ask() defaults to streaming=False."""
        response = await ask(
            objective="Non-streaming task",
            sdk=minimal_mock_sdk,
        )

        # Verify streaming is False
        assert response.streaming is False

        # Verify the transport received a Task call.
        assert len(require_mock_http_transport(minimal_mock_sdk).get_requests()) > 0
