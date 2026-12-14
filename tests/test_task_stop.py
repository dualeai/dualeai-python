"""Task stop requests, and the stopped terminal event read from a Task's stream."""

import json

import pytest

from dualeai import DualeAIAuthError, DualeAISDK, TaskStoppedError
from dualeai.config import DualeAIConfig
from dualeai.events.http_transport import HTTPTransportAuthError
from dualeai.models.problem_details import ProblemDetails
from dualeai.models.task_stop import TaskStopRequest
from tests.helpers.hpke_sessions import TENANT, TOKEN, StreamReply, accepted_submission, with_stream_session
from tests.mocks.mock_http import require_mock_http_transport

pytestmark = pytest.mark.usefixtures("disconnect_opened_transports")


@pytest.mark.unit
async def test_stop_task_posts_the_reason(minimal_mock_sdk: DualeAISDK) -> None:
    """The caller sends one field, and the platform acknowledges the request."""
    accepted = await minimal_mock_sdk.stop_task("task-stop-me-123456", "Wrong document supplied")

    assert accepted.task_id == "task-stop-me-123456"
    request = require_mock_http_transport(minimal_mock_sdk).get_requests()[-1]
    assert request["operation"] == "stop_task"
    assert request["task_id"] == "task-stop-me-123456"
    assert isinstance(request["request"], TaskStopRequest)
    assert request["request"].reason == "Wrong document supplied"


@pytest.mark.unit
async def test_refused_stop_raises_the_authorization_error(minimal_mock_sdk: DualeAISDK) -> None:
    """A stop without the permission raises from the stop call itself."""
    transport = require_mock_http_transport(minimal_mock_sdk)
    transport.fail_next_stop(
        HTTPTransportAuthError(
            "HTTP 403",
            problem_details=ProblemDetails(
                title="Forbidden",
                status=403,
                detail="synthetic",
                error_code="AUTHORIZATION_FAILED",
                retryable=False,
            ),
            status_code=403,
        )
    )

    with pytest.raises(DualeAIAuthError) as refused:
        await minimal_mock_sdk.stop_task("task-stop-me-123456", "Wrong document supplied")

    assert refused.value.problem_details is not None
    assert refused.value.problem_details.error_code == "AUTHORIZATION_FAILED"
    assert [record["operation"] for record in transport.get_requests()] == ["stop_task"]


@pytest.mark.unit
async def test_stop_task_rejects_an_empty_reason(minimal_mock_sdk: DualeAISDK) -> None:
    """A stop without a reason would reach the user as an empty explanation."""
    with pytest.raises(ValueError, match="Stop reason cannot be empty"):
        await minimal_mock_sdk.stop_task("task-stop-me-123456", "   ")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        ("stop_request", "Cost ceiling reached"),
        ("wallet_empty", "Add credits, then continue this Task."),
    ],
)
async def test_an_open_stream_ends_on_the_stop_and_raises_with_its_cause_and_reason(cause: str, reason: str) -> None:
    """A stopped task is a third terminal arm, not a transport failure, and the caller can tell a stop request
    from an empty prepaid wallet without reading the reason text.

    The stop arrives as the bytes of one server-sent event on the Task's stream, read by the real transport."""
    from dualeai import ask

    data = json.dumps({"type": "task.stopped", "timestamp": "2026-09-24T00:00:00Z", "cause": cause, "reason": reason})
    block = f"id: 1:1\nevent: task.stopped\ndata: {data}\n\n".encode()
    transport, _ = await with_stream_session([accepted_submission(), StreamReply([block])])
    sdk = DualeAISDK(
        config=DualeAIConfig(endpoint="https://api.example.test", token=TOKEN, tenant_id=TENANT),
        transport=transport,
        auto_start=False,
    )
    try:
        response = await ask("Start something long", task_id="task-open-stream-1234", sdk=sdk)
        with pytest.raises(TaskStoppedError) as stopped:
            await response.model()
    finally:
        await sdk.cleanup()
    assert (stopped.value.cause, stopped.value.reason) == (cause, reason)


@pytest.mark.unit
async def test_response_stop_is_the_same_call_without_the_task_id(minimal_mock_sdk: DualeAISDK) -> None:
    """The shortcut saves the caller from repeating an identifier it already holds."""
    from dualeai import ask

    response = await ask("Start something long", task_id="task-shortcut-123456", sdk=minimal_mock_sdk)

    accepted = await response.stop(reason="Wrong document supplied")

    assert accepted.task_id == response.task_id
    request = require_mock_http_transport(minimal_mock_sdk).get_requests()[-1]
    assert request["task_id"] == response.task_id
    assert isinstance(request["request"], TaskStopRequest)
    assert request["request"].reason == "Wrong document supplied"


@pytest.mark.unit
async def test_response_stop_rejects_an_empty_reason(minimal_mock_sdk: DualeAISDK) -> None:
    """The shortcut enforces the same contract as the client method."""
    from dualeai import ask

    response = await ask("Start something long", task_id="task-shortcut-654321", sdk=minimal_mock_sdk)

    with pytest.raises(ValueError, match="Stop reason cannot be empty"):
        await response.stop(reason="")
