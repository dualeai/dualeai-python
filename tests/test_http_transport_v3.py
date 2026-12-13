"""SDK-owned hpke-http/3 behavior with synthetic credentials and loopback TLS."""

import asyncio
import json
import secrets
import ssl
import weakref
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID

import aiohttp
import pytest
import trustme
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from freezegun import freeze_time
from hpke_http.middleware._discovery import KEY_MEDIA_TYPE, encode_key_record
from hpke_http.middleware.aiohttp import DiscoveredEndpoint, HPKEClientSession, HPKEResponse
from hpke_http.protocol import Header, ProtocolError, Response, Server, generate_key_pair
from hpke_http.transport import RESPONSE_MEDIA_TYPE, TransportError
from opentelemetry.sdk.trace import TracerProvider
from tenacity import wait_none
from yarl import URL

import dualeai.events.http_transport as transport_module
from dualeai import DualeAISDK
from dualeai._platform_token import PlatformToken, PlatformTokenIssueError, derive_psk
from dualeai.config import DualeAIConfig
from dualeai.events.client import CloudEventsClient
from dualeai.events.http_transport import (
    HTTPTransport,
    HTTPTransportAuthError,
    HTTPTransportConnectionError,
    HTTPTransportError,
    HTTPTransportResponseError,
    HTTPTransportStreamError,
)
from dualeai.exceptions import BusinessError, DualeAIAuthError, DualeAIConnectionError
from dualeai.models.attachment import Attachment
from dualeai.models.bridge import (
    AgentDeregistrationMessage,
    AgentHeartbeatMessage,
    AgentRegistrationMessage,
    BridgeContentDeltaResponse,
    BridgeTaskContinueRequest,
    BridgeTaskCreateRequest,
    BridgeToolResultsRequest,
    BridgeToolResultSuccess,
    HeartbeatStatus,
)
from dualeai.models.capability import Capability
from dualeai.models.library import (
    LibraryCreateRequest,
    LibraryDeleteRequest,
    LibraryDocumentCreateOperationRequest,
    LibraryDocumentCreatePartRef,
    LibraryDocumentCreateRequest,
    LibraryDocumentDeleteRequest,
    LibraryDocumentGetRequest,
    LibraryDocumentListRequest,
    LibraryDocumentUploadRequest,
    LibraryGetRequest,
    LibraryPatchRequest,
    LibraryUpdateRequest,
)
from dualeai.models.response_format import JsonSchemaResponseFormat, PredefinedResponseFormat
from dualeai.models.routing_policy import RoutingPolicy
from dualeai.models.task_stop import TaskStopRequest
from dualeai.response import StreamingContentEvent

_TOKEN = "dualeai_test_v3_token_padded_beyond_32_bytes"
_TENANT = "tenant-test"
_LIBRARY_ID = "018f35a8-2e90-7f2c-a6bb-9426f9c1f501"
_DOCUMENT_ID = "018f35a8-2e90-7f2c-a6bb-9426f9c1f502"
_UPLOAD_ID = "018f35a8-2e90-7f2c-a6bb-9426f9c1f503"
_BASE = f"https://api.example.test/v1/hpke/tenants/{_TENANT}"
_DATE = "2026-06-12T10:00:00Z"


def _library() -> dict[str, object]:
    return {
        "id": _LIBRARY_ID,
        "path": "projects/contracts",
        "tags": {},
        "updated_by": "user:test",
        "updated_at": _DATE,
        "created_at": _DATE,
        "deleted_at": None,
    }


def _document() -> dict[str, object]:
    return {
        "document_id": _DOCUMENT_ID,
        "library_id": _LIBRARY_ID,
        "filename": "contract.pdf",
        "description": "Contract",
        "content_type": None,
        "size_bytes": 10,
        "page_count": None,
        "created_at": _DATE,
        "deleted_at": None,
        "status": "queued",
        "progress_pct": None,
        "failure": None,
        "tags": {},
    }


def _response(status: int, body: object = None) -> HPKEResponse:
    payload = b"" if body is None else json.dumps(body).encode()
    return HPKEResponse(
        status=status,
        headers=[("content-type", "application/json")],
        body=payload,
        url=URL(_BASE),
        method="GET",
    )


@dataclass
class _Call:
    method: str
    url: str
    headers: dict[str, str]
    params: dict[str, str] | None
    body: object


class _FiniteSession:
    def __init__(self, responses: Sequence[HPKEResponse | BaseException]) -> None:
        self.responses = list(responses)
        self.calls: list[_Call] = []
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False

    async def request(self, method, url, *, headers=None, params=None, json=None):
        self.calls.append(_Call(method, url, dict(headers or {}), dict(params) if params else None, json))
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


_STUB_TOKEN = PlatformToken(
    psk_id=b"\x11" * 64,
    psk=b"dualeai_" + b"0" * 64,
    valid_until=datetime(2099, 1, 1, tzinfo=timezone.utc),
)
"""One credential for every stubbed transport, far from its replacement bands."""


_REPLACEMENT_TOKEN = PlatformToken(
    psk_id=b"\x22" * 64,
    psk=b"dualeai_" + b"1" * 64,
    valid_until=datetime(2099, 1, 1, tzinfo=timezone.utc),
)
"""What the owner hands back after a service refuses the first one.

A DIFFERENT IDENTIFIER, so a test can tell a re-keyed tunnel from a reused one.
With one token the transport could skip the rebuild entirely and still pass.
"""


class _HeldToken:
    """A credential owner holding one token, and a second after a refusal.

    Stands in for `PlatformTokenProvider`, whose own replacement bands are
    proved in `test_platform_token_rotation.py`. Here only the transport's
    reaction matters: what it does when a service rejects what it presented.
    """

    def __init__(self) -> None:
        self.refusals = 0

    async def get(self) -> PlatformToken:
        return _REPLACEMENT_TOKEN if self.refusals else _STUB_TOKEN

    def invalidate(self) -> None:
        self.refusals += 1


@asynccontextmanager
async def _source(*_args: object, **_kwargs: object) -> AsyncIterator[object]:
    """Stands in for `DiscoveredEndpoint`, so connecting reaches no network."""
    yield object()


_TOKENS_OF: "weakref.WeakKeyDictionary[HTTPTransport, _HeldToken]" = weakref.WeakKeyDictionary()
"""The credential owner each transport `_as_connected` opened was given, for the cases that observe it."""

_OPENED: list[HTTPTransport] = []
"""Every transport `_as_connected` opened, disconnected after each case."""


@pytest.fixture(autouse=True)
async def _disconnect_opened_transports() -> AsyncIterator[None]:
    yield
    while _OPENED:
        await _OPENED.pop().disconnect()


def _tokens_of(transport: HTTPTransport) -> _HeldToken:
    return _TOKENS_OF[transport]


async def _as_connected(transport: HTTPTransport, *, bridge: object, library: object) -> _HeldToken:
    """Open `transport` through `connect()`, its network substitution points standing in for the peers.

    `connect()` binds the first tunnel pair from the token the owner holds, so a later request reuses
    `bridge` and `library` unless the owner hands back a different token.
    """
    tokens = _HeldToken()
    sessions = [bridge, library]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transport_module, "make_connector", aiohttp.TCPConnector)
        patch.setattr(transport_module, "PlatformTokenProvider", lambda *_args: tokens)
        patch.setattr(transport_module, "DiscoveredEndpoint", _source)
        patch.setattr(transport_module, "HPKEClientSession", lambda *_args: sessions.pop(0))
        await transport.connect()
    _OPENED.append(transport)
    _TOKENS_OF[transport] = tokens
    return tokens


async def _with_session(
    responses: Sequence[HPKEResponse | BaseException], *, library: bool = True
) -> tuple[HTTPTransport, _FiniteSession]:
    transport = HTTPTransport("https://api.example.test", _TOKEN, _TENANT)
    session = _FiniteSession(responses)
    other = _FiniteSession([])
    await _as_connected(
        transport,
        bridge=other if library else session,
        library=session if library else other,
    )
    return transport, session


@pytest.mark.unit
def test_gateway_base_cannot_include_an_operation_path() -> None:
    with pytest.raises(ValueError, match="HTTPS Gateway base URL"):
        HTTPTransport("https://api.example.test/hpke", _TOKEN, _TENANT)


@pytest.mark.unit
async def test_public_library_routes_use_platform_token_without_api_token_headers() -> None:
    document_id = UUID(_DOCUMENT_ID)
    library_id = UUID(_LIBRARY_ID)
    upload = {
        "upload_id": _UPLOAD_ID,
        "parts": [{"part_number": 1, "upload_url": "https://s3.example.test/part", "offset": 0, "length": 10}],
        "expires_at": _DATE,
        "parts_expires_at": _DATE,
    }
    responses = [
        _response(201, _library()),
        _response(200, {"libraries": [_library()]}),
        _response(200, _library()),
        _response(200, _library()),
        _response(204),
        _response(200, {"documents": [_document()], "next_cursor": None}),
        _response(200, _document()),
        _response(204),
        _response(200, upload),
        _response(
            202,
            {
                "document_id": _DOCUMENT_ID,
                "library_id": _LIBRARY_ID,
                "status": "queued",
                "location": f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}/documents/{_DOCUMENT_ID}",
            },
        ),
    ]
    transport, session = await _with_session(responses)
    sdk = DualeAISDK(
        config=DualeAIConfig(endpoint="https://api.example.test", token=_TOKEN, tenant_id=_TENANT),
        transport=transport,
        auto_start=False,
    )
    try:
        created = await sdk.libraries.create(LibraryCreateRequest(path="projects/contracts"))
        listed = await sdk.libraries.list()
        fetched = await sdk.libraries.get(LibraryGetRequest(library_id=library_id))
        updated = await sdk.libraries.update(
            LibraryUpdateRequest(library_id=library_id, patch=LibraryPatchRequest(tags={}))
        )
        await sdk.libraries.delete(LibraryDeleteRequest(library_id=library_id))
        page = await sdk.libraries.list_documents(
            LibraryDocumentListRequest(library_id=library_id, limit=12, cursor="opaque +/=")
        )
        document = await sdk.libraries.get_document(
            LibraryDocumentGetRequest(library_id=library_id, document_id=document_id)
        )
        await sdk.libraries.delete_document(
            LibraryDocumentDeleteRequest(library_id=library_id, document_id=document_id)
        )
        await transport.create_document_upload(LibraryDocumentUploadRequest(size_bytes=10))
        receipt = await transport.create_library_document(
            LibraryDocumentCreateOperationRequest(
                library_id=library_id,
                document=LibraryDocumentCreateRequest(
                    upload_id=UUID(_UPLOAD_ID),
                    filename="contract.pdf",
                    description="Contract",
                    content_sha256="a" * 64,
                    size_bytes=10,
                    parts=[LibraryDocumentCreatePartRef(part_number=1, etag='"etag-1"')],
                ),
            )
        )
    finally:
        await sdk.cleanup()
    assert created.id == library_id
    assert [item.id for item in listed.libraries] == [library_id]
    assert fetched.id == updated.id == library_id
    assert [item.document_id for item in page.documents] == [document_id]
    assert document.document_id == document_id
    assert receipt.location == f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}/documents/{_DOCUMENT_ID}"
    assert [(call.method, urlsplit(call.url).path) for call in session.calls] == [
        ("POST", f"/v1/hpke/tenants/{_TENANT}"),
        ("GET", f"/v1/hpke/tenants/{_TENANT}"),
        ("GET", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}"),
        ("PATCH", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}"),
        ("DELETE", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}"),
        ("GET", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}/documents"),
        ("GET", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}/documents/{_DOCUMENT_ID}"),
        ("DELETE", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}/documents/{_DOCUMENT_ID}"),
        ("POST", f"/v1/hpke/tenants/{_TENANT}/document-uploads"),
        ("POST", f"/v1/hpke/tenants/{_TENANT}/{_LIBRARY_ID}/documents"),
    ]
    assert all("authorization" not in {name.lower() for name in call.headers} for call in session.calls)
    assert session.calls[3].body == {"tags": {}}
    assert session.calls[5].params == {"limit": "12", "cursor": "opaque +/="}
    assert session.calls[8].body == {"size_bytes": 10}
    document_body = session.calls[9].body
    assert isinstance(document_body, dict)
    assert document_body == {
        "upload_id": _UPLOAD_ID,
        "filename": "contract.pdf",
        "description": "Contract",
        "content_sha256": "a" * 64,
        "size_bytes": 10,
        "parts": [{"part_number": 1, "etag": '"etag-1"'}],
    }


@pytest.mark.unit
async def test_complete_logical_error_and_unchecked_failures_have_distinct_mapping() -> None:
    """A Library request maps HTTP 401 to an authentication rejection and HTTP 410 to a client rejection.

    An outer 503 or an HPKE authentication failure stays an unchecked connection failure without ProblemDetails.
    """
    problem = {"title": "Denied", "status": 401, "detail": "Synthetic denial", "error_code": "DENIED"}
    transport, _ = await _with_session([_response(401, problem)])
    with pytest.raises(HTTPTransportAuthError) as raised:
        await transport.list_libraries()
    assert raised.value.problem_details is not None
    assert raised.value.problem_details.error_code == "DENIED"

    transport, _ = await _with_session([TransportError("outer_status", "synthetic outer 503", status_code=503)])
    with pytest.raises(HTTPTransportConnectionError) as raised:
        await transport.list_libraries()
    assert raised.value.problem_details is None
    assert isinstance(raised.value.__cause__, TransportError)

    transport, _ = await _with_session([ProtocolError("authentication_failed", "synthetic bad tag")])
    with pytest.raises(HTTPTransportConnectionError) as raised:
        await transport.list_libraries()
    assert raised.value.problem_details is None
    assert isinstance(raised.value.__cause__, ProtocolError)

    transport, _ = await _with_session([_response(410, {"title": "Deleted", "status": 410})])
    with pytest.raises(HTTPTransportResponseError):
        await transport.list_libraries()


@pytest.mark.unit
async def test_delete_requires_checked_204_and_empty_body() -> None:
    transport, _ = await _with_session([_response(200, {})])
    with pytest.raises(HTTPTransportConnectionError, match="HTTP 200"):
        await transport.delete_library(LibraryDeleteRequest(library_id=UUID(_LIBRARY_ID)))

    transport, _ = await _with_session([_response(204, {"unexpected": True})])
    with pytest.raises(HTTPTransportConnectionError, match="contained a body"):
        await transport.delete_library(LibraryDeleteRequest(library_id=UUID(_LIBRARY_ID)))

    transport, _ = await _with_session([_response(302, _library())])
    with pytest.raises(HTTPTransportConnectionError, match="Unexpected logical HTTP 302"):
        await transport.get_library(LibraryGetRequest(library_id=UUID(_LIBRARY_ID)))


@pytest.mark.unit
async def test_library_rejects_malformed_checked_response() -> None:
    transport, _ = await _with_session([_response(200, {"libraries": "not-a-list"})])
    with pytest.raises(HTTPTransportConnectionError, match="Library list response did not match schema"):
        await transport.list_libraries()


def _agent_messages() -> tuple[AgentRegistrationMessage, AgentHeartbeatMessage, AgentDeregistrationMessage]:
    timestamp = datetime(2026, 9, 24, tzinfo=timezone.utc)
    process_id = UUID("0192d52a-7000-7000-8000-000000000010")
    publication_id = UUID("0192d52a-7000-7000-8000-000000000011")
    return (
        AgentRegistrationMessage(
            agent_id="agent_test",
            process_id=process_id,
            tools=[],
            config_hash="a" * 64,
            manifest_publication_id=publication_id,
            time=timestamp,
            sdk_version="0.1.0",
        ),
        AgentHeartbeatMessage(
            agent_id="agent_test",
            process_id=process_id,
            status=HeartbeatStatus.healthy,
            time=timestamp,
            config_hash="a" * 64,
            heartbeat_publication_id=publication_id,
        ),
        AgentDeregistrationMessage(
            agent_id="agent_test",
            process_id=process_id,
            deregistration_publication_id=publication_id,
            reason="shutdown",
            time=timestamp,
        ),
    )


@pytest.mark.unit
async def test_agent_lifecycle_and_task_stop_use_protected_finite_routes() -> None:
    registration, heartbeat, deregistration = _agent_messages()
    transport, session = await _with_session(
        [
            _response(202),
            _response(
                202,
                {
                    "server_received_at": _DATE,
                    "server_sent_at": _DATE,
                    "client_sent_at": _DATE,
                },
            ),
            _response(202),
            _response(202, {"task_id": "task-stop-me-123456", "accepted_at": _DATE}),
        ],
        library=False,
    )
    await transport.register_agent_manifest(registration)
    await transport.send_agent_heartbeat(heartbeat)
    await transport.deregister_agent_process(deregistration)
    accepted = await transport.stop_task("task-stop-me-123456", TaskStopRequest(reason="Synthetic stop"))
    assert accepted.task_id == "task-stop-me-123456"
    assert [urlsplit(call.url).path for call in session.calls] == [
        "/v1/hpke/agent/registration",
        "/v1/hpke/agent/heartbeat",
        "/v1/hpke/agent/deregistration",
        "/v1/hpke/tasks/task-stop-me-123456/stop",
    ]
    assert all(call.method == "POST" and "Authorization" not in call.headers for call in session.calls)
    registration_body = session.calls[0].body
    heartbeat_body = session.calls[1].body
    deregistration_body = session.calls[2].body
    assert isinstance(registration_body, dict)
    assert isinstance(heartbeat_body, dict)
    assert isinstance(deregistration_body, dict)
    assert registration_body["agent_id"] == "agent_test"
    assert heartbeat_body["status"] == "healthy"
    assert deregistration_body["reason"] == "shutdown"
    assert session.calls[3].body == {"reason": "Synthetic stop"}


@pytest.mark.unit
async def test_agent_lifecycle_rejects_wrong_accepted_status_and_malformed_replies() -> None:
    registration, heartbeat, deregistration = _agent_messages()

    transport, _ = await _with_session([_response(200)], library=False)
    with pytest.raises(HTTPTransportConnectionError, match="accepted response returned HTTP 200"):
        await transport.register_agent_manifest(registration)

    transport, _ = await _with_session([_response(202, {})], library=False)
    with pytest.raises(HTTPTransportConnectionError, match="accepted response contained an unexpected body"):
        await transport.deregister_agent_process(deregistration)

    transport, _ = await _with_session([_response(200, {})], library=False)
    with pytest.raises(HTTPTransportConnectionError, match="heartbeat response returned HTTP 200"):
        await transport.send_agent_heartbeat(heartbeat)

    transport, _ = await _with_session([_response(202, {})], library=False)
    with pytest.raises(HTTPTransportConnectionError, match="Heartbeat response did not match schema"):
        await transport.send_agent_heartbeat(heartbeat)


def _task_request(task_id: str = "task-synthetic-0001") -> BridgeTaskCreateRequest:
    return BridgeTaskCreateRequest(
        type="create",
        task_id=task_id,
        routing_policy=RoutingPolicy(),
        objective="Synthetic action",
        deadline=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )


def _completed_block(event_id: str = "1:1") -> bytes:
    data = (
        '{"type":"task.completed","timestamp":"2026-09-24T00:00:00Z",'
        '"result":{"completion":"done","validated_data":null}}'
    )
    return f"id: {event_id}\nevent: task.completed\ndata: {data}\n\n".encode()


def _delta_block(event_id: str, delta: str) -> bytes:
    data = json.dumps(
        {"type": "content.delta", "delta": delta, "generation": 1, "sequence": 0},
        separators=(",", ":"),
    )
    return f"id: {event_id}\nevent: content.delta\ndata: {data}\n\n".encode()


class _StreamReply:
    def __init__(self, blocks: list[bytes | BaseException], *, status: int = 200, mode: str = "sse") -> None:
        self.blocks = blocks
        self.status = status
        self.mode = mode
        self.closed = False

    async def read(self) -> bytes:
        chunks = []
        for block in self.blocks:
            if isinstance(block, BaseException):
                raise block
            chunks.append(block)
        return b"".join(chunks)

    async def iter_sse(self) -> AsyncIterator[bytes]:
        for block in self.blocks:
            if isinstance(block, BaseException):
                raise block
            yield block

    async def aclose(self) -> None:
        self.closed = True


class _StreamContext:
    def __init__(self, result: _StreamReply | BaseException) -> None:
        self.result = result

    async def __aenter__(self) -> _StreamReply:
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    async def __aexit__(self, *_args: object) -> None:
        if isinstance(self.result, _StreamReply):
            await self.result.aclose()


class _StreamSession(_FiniteSession):
    """Answers every call, finite or streamed, from one script in call order."""

    def __init__(self, results: list[HPKEResponse | _StreamReply | BaseException]) -> None:
        super().__init__([])
        self.results = results

    async def request(self, method, url, *, headers=None, params=None, json=None):
        self.calls.append(_Call(method, url, dict(headers or {}), dict(params) if params else None, json))
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        assert isinstance(result, HPKEResponse), "a finite request reads a finite reply"
        return result

    def stream(self, method, url, *, headers=None, json=None, timeout=None):
        self.calls.append(_Call(method, url, dict(headers or {}), None, json))
        result = self.results.pop(0)
        assert not isinstance(result, HPKEResponse), "a stream reads a streamed reply"
        return _StreamContext(result)


async def _with_stream_session(
    results: list[HPKEResponse | _StreamReply | BaseException],
) -> tuple[HTTPTransport, _StreamSession]:
    transport = HTTPTransport("https://api.example.test", _TOKEN)
    session = _StreamSession(results)
    await _as_connected(transport, bridge=session, library=_FiniteSession([]))
    return transport, session


def _accepted() -> HPKEResponse:
    """The Platform's answer to an accepted submission: 202 with no body."""
    return _response(202)


def _routes(session: _FiniteSession) -> list[tuple[str, str]]:
    return [(call.method, urlsplit(call.url).path) for call in session.calls]


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["create", "continue"])
async def test_a_task_is_submitted_to_the_tasks_route_then_read_by_its_identifier(kind: str) -> None:
    """The submission carries the Task identifier in its body; the stream is read with GET on that identifier."""
    request = (
        _task_request("task-route-0001")
        if kind == "create"
        else BridgeTaskContinueRequest(
            type="continue",
            task_id="task-route-0001",
            routing_policy=RoutingPolicy(),
            parent_task_id="parent-task-123",
            objective="Continue",
            deadline=datetime(2026, 12, 31, tzinfo=timezone.utc),
        )
    )
    transport, session = await _with_stream_session([_accepted(), _StreamReply([_completed_block()])])

    assert [event.data.type async for event in transport.run_task(request)] == ["task.completed"]

    assert _routes(session) == [("POST", "/v1/hpke/tasks"), ("GET", "/v1/hpke/tasks/task-route-0001")]
    submit, read = session.calls
    assert isinstance(submit.body, dict)
    assert (submit.body["type"], submit.body["task_id"]) == (kind, "task-route-0001")
    assert read.body is None
    assert "Last-Event-ID" not in submit.headers
    assert "Last-Event-ID" not in read.headers, "a new Task's stream is read from its first event"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("answer", "calls_at_acceptance"),
    [
        ("read_streams", [1]),
        ("read_resumes", [1]),
        ("submission_repeated", [2]),
        ("read_refused", [1]),
        ("submission_refused", []),
    ],
)
async def test_acceptance_is_reported_by_the_202_before_the_stream_is_read(
    monkeypatch, answer: str, calls_at_acceptance: list[int]
) -> None:
    """The 202 reports acceptance once, before the GET opens, even when reading is then refused.

    A failed or refused submission never reports it, and neither does a reconnecting read.
    """
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    problem = {"title": "Forbidden", "status": 403, "detail": "synthetic", "error_code": "DENIED", "retryable": False}
    scripts: dict[str, list[HPKEResponse | _StreamReply | BaseException]] = {
        "read_streams": [_accepted(), _StreamReply([_completed_block()])],
        "read_resumes": [
            _accepted(),
            _StreamReply([_delta_block("2:1", "first"), TransportError("network_error", "cut")]),
            _StreamReply([_completed_block("2:2")]),
        ],
        "submission_repeated": [
            TransportError("network_error", "no answer"),
            _accepted(),
            _StreamReply([_completed_block()]),
        ],
        "read_refused": [_accepted(), _StreamReply([json.dumps(problem).encode()], status=403, mode="finite")],
        "submission_refused": [_response(403, problem)],
    }
    transport, session = await _with_stream_session(scripts[answer])
    seen: list[int] = []
    stream = transport.run_task(
        _task_request("task-accept-0001"), accepted_callback=lambda: seen.append(len(session.calls))
    )

    if answer.endswith("_refused"):
        with pytest.raises(HTTPTransportAuthError):
            _ = [event async for event in stream]
    else:
        assert [event.data.type async for event in stream][-1] == "task.completed"
    # The session records each call as it is made, so the count at acceptance is the POST that got the 202.
    assert seen == calls_at_acceptance


@pytest.mark.unit
async def test_tool_results_are_submitted_then_read_after_the_triggering_event() -> None:
    """Tool Results go to the tasks route; the Task's stream resumes after the cursor of the triggering tool.use."""
    results = BridgeToolResultsRequest(
        type="tool_results",
        task_id="task-tool-0001",
        tool_results=[BridgeToolResultSuccess(type="success", tool_call_id="call-123456789", output={"ok": True})],
    )
    transport, session = await _with_stream_session([_accepted(), _StreamReply([_completed_block("42:4")])])

    events = [event.id async for event in transport.submit_tool_results(results, last_event_id="42:3")]

    assert events == ["42:4"]
    assert _routes(session) == [("POST", "/v1/hpke/tasks"), ("GET", "/v1/hpke/tasks/task-tool-0001")]
    submit, read = session.calls
    assert submit.body == {
        "type": "tool_results",
        "task_id": "task-tool-0001",
        "tool_results": [{"type": "success", "tool_call_id": "call-123456789", "output": {"ok": True}}],
    }
    assert "Last-Event-ID" not in submit.headers
    assert (read.body, read.headers["Last-Event-ID"]) == (None, "42:3")


@pytest.mark.unit
@pytest.mark.parametrize(
    "answer",
    [pytest.param(_response(200), id="200"), pytest.param(_response(202, {"task_id": "x"}), id="202-with-body")],
)
async def test_a_submission_is_accepted_only_by_an_empty_202(answer: HPKEResponse) -> None:
    """Any other success answer to the submission is a protocol error: nothing is read and nothing is accepted."""
    transport, session = await _with_stream_session([answer])
    accepted: list[str] = []

    with pytest.raises(HTTPTransportConnectionError):
        _ = [
            event
            async for event in transport.run_task(
                _task_request("task-answer-0001"), accepted_callback=lambda: accepted.append("accepted")
            )
        ]

    assert _routes(session) == [("POST", "/v1/hpke/tasks")]
    assert accepted == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("policy", "wire_policy"),
    [
        pytest.param(None, {}, id="default-empty-object"),
        pytest.param(
            RoutingPolicy(target_accuracy=0.9, cost_sensitivity=None),
            {"target_accuracy": 0.9, "cost_sensitivity": None},
            id="sent-fields-and-explicit-null",
        ),
    ],
)
async def test_sdk_tasks_send_a_required_policy_object(
    policy: RoutingPolicy | None, wire_policy: dict[str, object]
) -> None:
    """Creation and continuation send an object, retaining only the policy fields set by the caller."""
    transport, session = await _with_stream_session(
        [_accepted(), _StreamReply([_completed_block()]), _accepted(), _StreamReply([_completed_block()])]
    )
    sdk = DualeAISDK(
        config=DualeAIConfig(endpoint="https://api.example.test", token=_TOKEN, tenant_id=_TENANT),
        transport=transport,
        auto_start=False,
    )
    try:
        parent = await sdk.submit_task(
            "Synthetic action", capabilities=[], routing_policy=policy, task_id="task-policy-parent"
        )
        await parent.task
        child = await parent.next("Continue", routing=policy, task_id="task-policy-child")
        await child.task
    finally:
        await sdk.cleanup()

    create_call, _, continue_call, _ = session.calls
    for call in (create_call, continue_call):
        assert isinstance(call.body, dict)
        assert call.body["routing_policy"] == wire_policy


@pytest.mark.unit
async def test_task_create_fields_reach_the_hpke_session_with_wire_aliases() -> None:
    request = BridgeTaskCreateRequest(
        type="create",
        task_id="task-wire-fields",
        objective="do it",
        deadline=datetime(2026, 12, 31, tzinfo=timezone.utc),
        routing_policy=RoutingPolicy(target_accuracy=0.9, required_capabilities=[Capability.long_context]),
        response_format=JsonSchemaResponseFormat(json_schema={"type": "object"}),
        response_stream=True,
        attachments=[Attachment(key="attachment-key", filename="report.pdf", description="Quarterly report")],
    )
    transport, session = await _with_stream_session([_accepted(), _StreamReply([_completed_block()])])

    assert [event.data.type async for event in transport.run_task(request)] == ["task.completed"]

    call = session.calls[0]
    assert (call.method, urlsplit(call.url).path) == ("POST", "/v1/hpke/tasks")
    body = call.body
    assert isinstance(body, dict)
    assert body["response_stream"] is True
    assert body["routing_policy"] == {"target_accuracy": 0.9, "required_capabilities": ["long_context"]}
    assert body["response_format"] == {"json_schema": {"type": "object"}}
    assert body["attachments"] == [
        {"key": "attachment-key", "filename": "report.pdf", "description": "Quarterly report"}
    ]


@pytest.mark.unit
async def test_task_rejected_finite_reply_keeps_problem_and_does_not_retry(monkeypatch) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    problem = {
        "title": "Invalid continuation",
        "status": 422,
        "detail": "The parent cannot be continued",
        "error_code": "INVALID_CONTINUATION",
        "retryable": False,
    }
    transport, session = await _with_stream_session([_response(422, problem)])
    continuation = BridgeTaskContinueRequest(
        type="continue",
        task_id="child-task",
        routing_policy=RoutingPolicy(),
        parent_task_id="parent-task-123",
        objective="Continue",
        deadline=datetime(2026, 8, 3, 12, tzinfo=timezone.utc),
    )

    with pytest.raises(HTTPTransportResponseError) as raised:
        _ = [event async for event in transport.run_task(continuation)]

    assert len(session.calls) == 1
    assert raised.value.problem_details is not None
    assert raised.value.problem_details.error_code == "INVALID_CONTINUATION"
    assert raised.value.problem_details.retryable is False


@pytest.mark.unit
async def test_active_trace_context_reaches_protected_logical_request() -> None:
    transport, session = await _with_stream_session([_accepted(), _StreamReply([_completed_block()])])
    tracer = TracerProvider().get_tracer("sdk-transport-test")

    with tracer.start_as_current_span("task") as span:
        assert [event.data.type async for event in transport.run_task(_task_request())] == ["task.completed"]
        context = span.get_span_context()

    traceparent = f"00-{context.trace_id:032x}-{context.span_id:016x}-{context.trace_flags:02x}"
    assert [call.headers["traceparent"] for call in session.calls] == [traceparent, traceparent]


@pytest.mark.unit
async def test_task_resumes_after_nonterminal_event_and_closes_each_stream(monkeypatch) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    first = _StreamReply([_delta_block("5:1", "first"), TransportError("network_error", "synthetic disconnect")])
    second = _StreamReply([_completed_block("5:2")])
    transport, session = await _with_stream_session([_accepted(), first, second])
    client = CloudEventsClient(DualeAIConfig(token=_TOKEN), transport=transport)
    await client.connect()
    delivered: list[StreamingContentEvent] = []
    try:
        result = await client.run_task(
            request=_task_request("task-resume-01"),
            content_callback=delivered.append,
        )
    finally:
        await client.disconnect()
    assert result.type == "task.completed"
    assert delivered == [BridgeContentDeltaResponse(type="content.delta", delta="first", generation=1, sequence=0)]
    assert _routes(session) == [
        ("POST", "/v1/hpke/tasks"),
        ("GET", "/v1/hpke/tasks/task-resume-01"),
        ("GET", "/v1/hpke/tasks/task-resume-01"),
    ]
    assert session.calls[2].headers["Last-Event-ID"] == "5:1"
    assert all("Authorization" not in call.headers for call in session.calls)
    assert all(call.headers["Accept"] == "text/event-stream" for call in session.calls if call.method == "GET")
    assert first.closed and second.closed


@pytest.mark.unit
@pytest.mark.parametrize("discovery_error", ["discovery_network", "discovery_expired"])
async def test_task_repeats_an_unanswered_submission_but_never_retries_tampering(
    monkeypatch, discovery_error: str
) -> None:
    """A submission that got no answer is sent again with the same body; a tampered answer is never retried."""
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    transport, session = await _with_stream_session(
        [
            TransportError(discovery_error, "synthetic pre-start discovery failure"),
            _accepted(),
            _StreamReply([_completed_block()]),
        ]
    )
    assert len([event async for event in transport.run_task(_task_request())]) == 1
    assert [call.method for call in session.calls] == ["POST", "POST", "GET"]
    assert session.calls[0].body == session.calls[1].body

    transport, session = await _with_stream_session([ProtocolError("authentication_failed", "synthetic bad tag")])
    with pytest.raises(HTTPTransportStreamError) as raised:
        _ = [event async for event in transport.run_task(_task_request())]
    assert isinstance(raised.value.__cause__, ProtocolError)
    assert len(session.calls) == 1


@pytest.mark.unit
async def test_task_recovers_from_missing_end_with_the_last_delivered_cursor(monkeypatch) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    first = _StreamReply([_delta_block("10:1", "first"), ProtocolError("malformed_envelope", "missing END")])
    second = _StreamReply([_completed_block("10:2")])
    transport, session = await _with_stream_session([_accepted(), first, second])
    events = [event async for event in transport.run_task(_task_request())]
    assert [event.id for event in events] == ["10:1", "10:2"]
    assert [call.method for call in session.calls] == ["POST", "GET", "GET"]
    assert session.calls[2].headers["Last-Event-ID"] == "10:1"


@pytest.mark.unit
async def test_public_terminal_consumer_closes_live_iterator() -> None:
    reply = _StreamReply([_completed_block(), AssertionError("read past terminal")])
    transport, session = await _with_stream_session([_accepted(), reply])
    client = CloudEventsClient(DualeAIConfig(token=_TOKEN), transport=transport)
    await client.connect()
    try:
        result = await client.run_task(request=_task_request("task-terminal-0001"))

        assert result.type == "task.completed"
        assert reply.closed is True
        assert len(session.calls) == 2
    finally:
        await client.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("submit_results", [False, True])
async def test_closing_task_iterator_closes_protected_stream(submit_results: bool) -> None:
    reply = _StreamReply([_completed_block()])
    transport, _ = await _with_stream_session([_accepted(), reply])
    stream = (
        transport.submit_tool_results(
            BridgeToolResultsRequest(
                type="tool_results",
                task_id="task-synthetic-0001",
                tool_results=[BridgeToolResultSuccess(type="success", tool_call_id="call_1", output="done")],
            ),
        )
        if submit_results
        else transport.run_task(_task_request())
    )

    assert (await anext(stream)).data.type == "task.completed"
    await stream.aclose()

    assert reply.closed


@pytest.mark.unit
@pytest.mark.parametrize("source", ["outer_status", "discovery_status", "logical"])
@pytest.mark.parametrize(
    ("status", "retry"), [(499, False), (500, True), (501, True), (503, True), (599, True), (600, False)]
)
async def test_task_retries_actual_http_5xx(monkeypatch, source: str, status: int, retry: bool) -> None:
    """The 5xx rule uses the received status, even without a problem body."""
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    rejected = (
        HPKEResponse(status=status, headers=[], body=b"unstructured error", url=URL(_BASE), method="POST")
        if source == "logical"
        else TransportError(source, "synthetic rejection", status_code=status)
    )
    transport, session = await _with_stream_session([rejected, _accepted(), _StreamReply([_completed_block()])])
    try:
        if retry:
            assert [event.data.type async for event in transport.run_task(_task_request())] == ["task.completed"]
        else:
            with pytest.raises(HTTPTransportError):
                _ = [event async for event in transport.run_task(_task_request())]
        assert [call.method for call in session.calls] == (["POST", "POST", "GET"] if retry else ["POST"])
        assert all(call.body == session.calls[0].body for call in session.calls if call.method == "POST")
    finally:
        await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("status", "body_status", "flag", "retry"),
    [
        (418, 418, True, True),
        (418, 418, False, False),
        (418, 418, None, False),
        (401, 401, True, True),
        (403, 403, True, True),
        (503, 400, False, True),
        (400, 503, False, False),
        (503, 503, None, True),
    ],
)
async def test_task_retry_flag_and_http_status_are_independent(monkeypatch, status, body_status, flag, retry) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    problem = {
        "title": "Task request failed",
        "status": body_status,
        "detail": "synthetic",
        "error_code": "INTERNAL_ERROR",
    }
    if flag is not None:
        problem["retryable"] = flag
    rejected = _StreamReply([json.dumps(problem).encode()], status=status, mode="finite")
    transport, session = await _with_stream_session(
        [
            _accepted(),
            _StreamReply([_delta_block("7:1", "first"), TransportError("network_error", "cut")]),
            rejected,
            _StreamReply([_completed_block("7:2")]),
        ]
    )
    client = CloudEventsClient(DualeAIConfig(token=_TOKEN), transport=transport)
    await client.connect()
    try:
        if retry:
            assert (await client.run_task(request=_task_request())).type == "task.completed"
        else:
            with pytest.raises(BusinessError) as error:
                await client.run_task(request=_task_request())
            assert error.value.problem_details is not None
            assert error.value.problem_details.status == body_status
            assert error.value.context.metadata is not None
            assert error.value.context.metadata["http_status"] == status
        assert [call.method for call in session.calls] == (
            ["POST", "GET", "GET", "GET"] if retry else ["POST", "GET", "GET"]
        )
        assert all(call.body is None and call.headers["Last-Event-ID"] == "7:1" for call in session.calls[2:])
        assert _tokens_of(transport).refusals == 0
    finally:
        await client.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cause", "retry"),
    [
        (aiohttp.ClientConnectionError("cut"), True),
        (aiohttp.ClientPayloadError("cut body"), True),
        (ConnectionResetError("reset"), True),
        (asyncio.TimeoutError(), True),
        (ssl.SSLEOFError("TLS connection cut"), True),
        (ssl.SSLCertVerificationError("untrusted"), False),
        (aiohttp.ServerFingerprintMismatch(b"expected", b"actual", "example.test", 443), False),
        (ssl.SSLError("wrong protocol"), False),
        (TypeError("programming fault"), False),
    ],
)
async def test_task_classifies_network_wrappers_by_cause(monkeypatch, cause: Exception, retry: bool) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    failure = TransportError("network_error", "wrapped")
    failure.__cause__ = cause
    transport, session = await _with_stream_session([failure, _accepted(), _StreamReply([_completed_block()])])
    try:
        if retry:
            assert [event.data.type async for event in transport.run_task(_task_request())] == ["task.completed"]
        else:
            with pytest.raises(HTTPTransportStreamError) as error:
                _ = [event async for event in transport.run_task(_task_request())]
            assert error.value.__cause__ is failure
        assert [call.method for call in session.calls] == (["POST", "POST", "GET"] if retry else ["POST"])
    finally:
        await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("succeeds", [False, True])
async def test_task_asyncio_timeout_recovers_or_reports_final_context(monkeypatch, succeeds: bool) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    first = _StreamReply([_delta_block("11:1", "first"), asyncio.TimeoutError()])
    tail = [_StreamReply([_completed_block("11:2")])] if succeeds else [asyncio.TimeoutError() for _ in range(4)]
    transport, session = await _with_stream_session([_accepted(), first, *tail])
    client = CloudEventsClient(DualeAIConfig(token=_TOKEN), transport=transport)
    await client.connect()
    try:
        if succeeds:
            assert (await client.run_task(request=_task_request("task-timeout"))).type == "task.completed"
        else:
            with pytest.raises(DualeAIConnectionError) as error:
                await client.run_task(request=_task_request("task-timeout"))
            assert error.value.context.operation == "task_run"
            assert error.value.context.task_id == "task-timeout"
            assert error.value.context.retry_attempt == 4
            assert error.value.context.metadata is not None
            assert error.value.context.metadata["last_event_id"] == "11:1"
            assert error.value.context.metadata["logical_method"] == "GET"
        assert [call.method for call in session.calls] == ["POST", "GET", *(["GET"] * (1 if succeeds else 4))]
    finally:
        await client.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("has_delta", [False, True])
async def test_task_checked_eof_resumes_without_repeating_post(monkeypatch, has_delta: bool) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    first = _StreamReply([_delta_block("4:1", "first")] if has_delta else [])
    transport, session = await _with_stream_session([_accepted(), first, _StreamReply([_completed_block("4:2")])])
    try:
        events = [event async for event in transport.run_task(_task_request())]
        assert [event.data.type for event in events] == (["content.delta"] if has_delta else []) + ["task.completed"]
        assert [call.method for call in session.calls] == ["POST", "GET", "GET"]
        assert session.calls[2].body is None
        assert session.calls[2].headers.get("Last-Event-ID") == ("4:1" if has_delta else None)
        assert first.closed
    finally:
        await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("operation", ["task_run", "task_continue", "tool_results"])
async def test_task_error_context_identifies_the_operation(operation: str) -> None:
    """An HTTP 403 on a Task call raises ``DualeAIAuthError`` whose context names the operation and the Task."""
    problem = {"title": "Denied", "status": 403, "detail": "synthetic", "error_code": "DENIED", "retryable": False}
    transport, session = await _with_stream_session([_response(403, problem)])
    client = CloudEventsClient(DualeAIConfig(token=_TOKEN), transport=transport)
    await client.connect()
    try:
        with pytest.raises(DualeAIAuthError) as raised:
            if operation == "tool_results":
                await client.submit_tool_results(
                    request=BridgeToolResultsRequest(
                        type="tool_results",
                        task_id="task-context",
                        tool_results=[BridgeToolResultSuccess(type="success", tool_call_id="call-1", output="done")],
                    ),
                    last_event_id="1:2",
                )
            else:
                request = (
                    _task_request("task-context")
                    if operation == "task_run"
                    else BridgeTaskContinueRequest(
                        type="continue",
                        task_id="task-context",
                        routing_policy=RoutingPolicy(),
                        parent_task_id="parent-task-123",
                        objective="continue",
                        deadline=_task_request().deadline,
                    )
                )
                await client.run_task(request=request)
        context = raised.value.context
        assert context.operation == operation
        assert context.task_id == "task-context"
        assert context.retry_attempt == 0
        assert context.error_code == "DENIED"
        assert context.metadata is not None
        assert context.metadata["http_status"] == 403
        assert context.metadata["logical_method"] == "POST"
        assert context.metadata.get("last_event_id") == ("1:2" if operation == "tool_results" else None)
        assert raised.value.problem_details is not None
        assert raised.value.problem_details.retryable is False
        assert len(session.calls) == 1
    finally:
        await client.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("established", [False, True])
async def test_tool_results_repeat_the_submission_until_its_202_then_read_from_the_triggering_cursor(
    monkeypatch, established: bool
) -> None:
    """Before the 202 a failure repeats the same Tool Results; after it, every read starts at the triggering cursor."""
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    if established:
        failure = TransportError("network_error", "response body interrupted")
        failure.__cause__ = aiohttp.ClientPayloadError("response body interrupted")
        script: list[HPKEResponse | _StreamReply | BaseException] = [_accepted(), _StreamReply([failure])]
    else:
        script = [TransportError("outer_status", "unavailable", status_code=503), _accepted()]
    transport, session = await _with_stream_session([*script, _StreamReply([_completed_block("8:2")])])
    results = BridgeToolResultsRequest(
        type="tool_results",
        task_id="task-tool-0001",
        tool_results=[BridgeToolResultSuccess(type="success", tool_call_id="call-123", output={"ok": True})],
    )
    try:
        assert [event.data.type async for event in transport.submit_tool_results(results, last_event_id="8:1")] == [
            "task.completed"
        ]
        assert [call.method for call in session.calls] == (
            ["POST", "GET", "GET"] if established else ["POST", "POST", "GET"]
        )
        posts = [call for call in session.calls if call.method == "POST"]
        reads = [call for call in session.calls if call.method == "GET"]
        assert all(call.body == posts[0].body and "Last-Event-ID" not in call.headers for call in posts)
        assert all(call.body is None and call.headers["Last-Event-ID"] == "8:1" for call in reads)
    finally:
        await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("fifth_succeeds", [False, True])
async def test_task_mixed_budget_counts_renewal_without_an_http_request(monkeypatch, fifth_succeeds: bool) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    first = _StreamReply([_delta_block("9:1", "first"), TransportError("network_error", "cut")])
    problem = {"title": "Busy", "detail": "synthetic", "status": 418, "retryable": True, "error_code": "BUSY"}
    final = _StreamReply([_completed_block("9:2")]) if fifth_succeeds else asyncio.TimeoutError()
    transport, session = await _with_stream_session(
        [
            _accepted(),
            first,
            TransportError("outer_status", "unavailable", status_code=503),
            _StreamReply([json.dumps(problem).encode()], status=418, mode="finite"),
            final,
            _StreamReply([_completed_block("9:2")]),
        ]
    )
    acquisitions = 0

    async def renew() -> PlatformToken:
        nonlocal acquisitions
        acquisitions += 1
        if acquisitions == 2:
            raise PlatformTokenIssueError(503, None)
        return _STUB_TOKEN

    monkeypatch.setattr(_tokens_of(transport), "get", renew)
    try:
        if fifth_succeeds:
            assert [event.id async for event in transport.run_task(_task_request())] == ["9:1", "9:2"]
        else:
            with pytest.raises(HTTPTransportStreamError):
                _ = [event async for event in transport.run_task(_task_request())]
        assert acquisitions == 5
        assert [call.method for call in session.calls] == ["POST", "GET", "GET", "GET", "GET"]
        assert all(call.headers["Last-Event-ID"] == "9:1" and call.body is None for call in session.calls[2:])
        assert first.closed
    finally:
        await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("fault", ["outer_status", "discovery_status", "logical", "eof"])
async def test_task_exhaustion_reports_the_last_failure(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    problem = {"title": "Busy", "status": 503, "detail": "synthetic", "error_code": "BUSY", "retryable": False}
    failures = [
        _StreamReply([])
        if fault == "eof"
        else _StreamReply([json.dumps(problem).encode()], status=503, mode="finite")
        if fault == "logical"
        else TransportError(fault, "unavailable", status_code=503)
        for _ in range(4)
    ]
    first = _StreamReply([_delta_block("12:1", "first"), TransportError("network_error", "lost")])
    transport, session = await _with_stream_session(
        [_accepted(), first, *failures, _StreamReply([_completed_block("12:2")])]
    )
    client = CloudEventsClient(DualeAIConfig(token=_TOKEN), transport=transport)
    await client.connect()
    try:
        with pytest.raises(DualeAIConnectionError) as raised:
            await client.run_task(request=_task_request("task-exhausted"))
        context = raised.value.context
        assert context.operation == "task_run"
        assert context.task_id == "task-exhausted"
        assert context.retry_attempt == 4
        assert context.error_code == {"logical": "BUSY", "eof": "stream_incomplete"}.get(fault, fault)
        assert context.metadata == {
            "logical_method": "GET",
            "last_event_id": "12:1",
            **({} if fault == "eof" else {"http_status": 503}),
        }
        assert raised.value.__cause__ is not None
        assert (raised.value.problem_details is not None) == (fault == "logical")
        assert [call.method for call in session.calls] == ["POST", "GET", "GET", "GET", "GET", "GET"]
        assert first.closed
    finally:
        await client.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("failure", "retry"),
    [
        (asyncio.TimeoutError(), True),
        (aiohttp.ClientConnectionError("lost"), True),
        (ValueError("malformed token response"), False),
        (aiohttp.ServerFingerprintMismatch(b"expected", b"actual", "example.test", 443), False),
    ],
)
async def test_task_renewal_classifies_its_original_cause(monkeypatch, failure: Exception, retry: bool) -> None:
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    transport, session = await _with_stream_session(
        [
            _accepted(),
            _StreamReply([_delta_block("6:1", "first"), TransportError("network_error", "lost")]),
            _StreamReply([_completed_block("6:2")]),
        ]
    )
    acquisitions = 0

    async def renew() -> PlatformToken:
        nonlocal acquisitions
        acquisitions += 1
        if acquisitions == 2:
            raise failure
        return _STUB_TOKEN

    monkeypatch.setattr(_tokens_of(transport), "get", renew)
    try:
        if retry:
            assert [event.id async for event in transport.run_task(_task_request())] == ["6:1", "6:2"]
        else:
            with pytest.raises(HTTPTransportConnectionError) as raised:
                _ = [event async for event in transport.run_task(_task_request())]
            assert raised.value.__cause__ is failure
            assert raised.value.context is not None
            assert raised.value.context.retry_attempt == 1
        assert acquisitions == (3 if retry else 2)
        assert [call.method for call in session.calls] == (["POST", "GET", "GET"] if retry else ["POST", "GET"])
    finally:
        await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("terminal", ["task.completed", "task.error", "task.stopped"])
async def test_task_terminal_does_not_read_or_retry_past_the_result(terminal: str) -> None:
    payload = {
        "type": terminal,
        "timestamp": "2026-09-24T00:00:00Z",
        **(
            {"result": {"completion": "done", "validated_data": None}}
            if terminal == "task.completed"
            else {"reason": "requested"}
            if terminal == "task.stopped"
            else {
                "data": {
                    "title": "Failed",
                    "status": 503,
                    "detail": "synthetic",
                    "error_code": "FAILED",
                    "retryable": True,
                }
            }
        ),
    }
    data = json.dumps(payload)
    block = f"id: 13:1\nevent: {terminal}\ndata: {data}\n\n".encode()
    reply = _StreamReply([block, AssertionError("read past terminal")])
    transport, session = await _with_stream_session([_accepted(), reply])
    try:
        assert [event.data.type async for event in transport.run_task(_task_request())] == [terminal]
        assert reply.closed
        assert len(session.calls) == 2
    finally:
        await transport.disconnect()


@pytest.mark.unit
async def test_task_cancellation_during_backoff_closes_the_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeping = asyncio.Event()

    async def sleep(_delay: float) -> None:
        sleeping.set()
        await asyncio.Future()

    retrying = transport_module.AsyncRetrying
    monkeypatch.setattr(transport_module, "AsyncRetrying", lambda **kwargs: retrying(sleep=sleep, **kwargs))
    reply = _StreamReply([_delta_block("14:1", "first"), TransportError("network_error", "lost")])
    transport, session = await _with_stream_session([_accepted(), reply])
    stream = transport.run_task(_task_request())
    try:
        assert (await anext(stream)).id == "14:1"
        waiting = asyncio.create_task(anext(stream))
        await asyncio.wait_for(sleeping.wait(), timeout=1)
        assert reply.closed
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert len(session.calls) == 2
    finally:
        await stream.aclose()
        await transport.disconnect()


@pytest.mark.integration
@pytest.mark.timeout(10)
@pytest.mark.parametrize(
    "fault",
    [
        "outer_initial",
        "outer_resume",
        "logical_503",
        "logical_retryable",
        "discovery_503",
        "eof_empty",
        "eof_delta",
        "finite_integrity",
        "sse_integrity",
    ],
)
async def test_real_tls_task_recovery(  # noqa: PLR0915 - one local peer exercises the native HPKE adapter
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """The native adapter maps actual wire failures into bounded task recovery.

    An altered encrypted record, finite or SSE, fails authentication before delivery and is not retried.
    """
    pair = generate_key_pair()
    recipient = b"recovery-key"
    server = Server(pair.private_key, recipient)
    ca = trustme.CA()
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("localhost").configure_cert(server_ssl)
    client_ssl = ssl.create_default_context()
    ca.configure_trust(client_ssl)
    monkeypatch.setattr(transport_module, "make_connector", lambda: aiohttp.TCPConnector(ssl=client_ssl))
    monkeypatch.setattr(transport_module, "PlatformTokenProvider", lambda *_args: _HeldToken())
    monkeypatch.setattr(transport_module, "wait_exponential_jitter", lambda **_kwargs: wait_none())
    calls: list[tuple[str, str, dict[str, str], bytes]] = []
    discoveries = 0
    submissions = 0
    reads = 0

    async def endpoint(request: web.Request) -> web.Response:  # noqa: PLR0912, PLR0915 - explicit wire fault cases
        nonlocal discoveries, submissions, reads
        if request.method == "GET":
            discoveries += 1
            if fault == "discovery_503" and discoveries == 1:
                return web.Response(status=503)
            return web.Response(body=encode_key_record(recipient, server.public_key, 60), content_type=KEY_MEDIA_TYPE)
        raw = await request.read()
        length = server.stream_start_length(raw)
        assert length is not None
        opened = server.preparse_stream(raw[:length]).authenticate(_STUB_TOKEN.psk).admit(accepted=True)
        try:
            offset, body = length, bytearray()
            while offset < len(raw):
                consumed, record = opened.feed(raw, offset)
                assert consumed > 0
                offset += consumed
                if record is not None and record[0] == "data":
                    body.extend(record[1])
            right = opened.finish_eof()
            try:
                head = opened.head
                calls.append((head.method.value, head.path, {h.name: h.value for h in head.headers}, bytes(body)))
                if head.method.value == "POST":
                    submissions += 1
                    if fault == "outer_initial" and submissions == 1:
                        return web.Response(status=503)
                    status, answer = 202, b""
                    if submissions == 1 and fault in {"logical_503", "logical_retryable"}:
                        status = 418 if fault == "logical_retryable" else 503
                        answer = json.dumps(
                            {
                                "title": "Busy",
                                "status": status,
                                "detail": "synthetic",
                                "error_code": "BUSY",
                                "retryable": True,
                            }
                        ).encode()
                    envelope = right.protect_response(Response(status, (), answer))
                    if fault == "finite_integrity":
                        envelope = envelope[:-1] + bytes([envelope[-1] ^ 1])
                    return web.Response(body=envelope, content_type=RESPONSE_MEDIA_TYPE)
                reads += 1
                if fault == "outer_resume" and reads == 2:
                    return web.Response(status=503)
                sealer, start = right.into_sealer(200, (Header("content-type", "text/event-stream"),))
                try:
                    wire = bytearray(start)
                    if reads == 1 and fault in {"outer_resume", "eof_empty", "eof_delta"}:
                        if fault != "eof_empty":
                            wire.extend(sealer.seal_sse_block(_delta_block("3:1", "first")))
                    elif fault == "sse_integrity":
                        block = sealer.seal_sse_block(_delta_block("3:1", "untrusted"))
                        wire.extend(block[:-1] + bytes([block[-1] ^ 1]))
                    else:
                        wire.extend(sealer.seal_sse_block(_completed_block("3:2")))
                    if not (fault == "outer_resume" and reads == 1):
                        wire.extend(sealer.finish())
                    return web.Response(body=bytes(wire), content_type=RESPONSE_MEDIA_TYPE)
                finally:
                    sealer.close()
            finally:
                right.close()
        finally:
            opened.close()

    peer_errors: list[Exception] = []

    async def checked_endpoint(request: web.Request) -> web.Response:
        try:
            return await endpoint(request)
        except Exception as error:
            # aiohttp turns handler exceptions into 500s that the SDK can recover.
            peer_errors.append(error)
            raise

    app = web.Application()
    app.router.add_route("*", "/http-bridge/v1/hpke", checked_endpoint)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_ssl)
    await site.start()
    config = DualeAIConfig(endpoint=f"https://localhost:{runner.addresses[0][1]}", token=_TOKEN)
    client = CloudEventsClient(config)
    delivered: list[StreamingContentEvent] = []
    try:
        await client.connect()
        if fault in {"finite_integrity", "sse_integrity"}:
            with pytest.raises(DualeAIConnectionError) as error:
                await client.run_task(
                    request=_task_request("task-native"),
                    content_callback=delivered.append,
                )
            assert error.value.context.error_code == "authentication_failed"
            assert error.value.problem_details is None
            assert error.value.context.retry_attempt == 0
        else:
            result = await client.run_task(
                request=_task_request("task-native"),
                content_callback=delivered.append,
            )
            assert result.type == "task.completed"
            assert result.result.completion == "done"
    finally:
        await client.disconnect()
        await runner.cleanup()
        server.close()
    assert not peer_errors, f"Local HPKE peer failed: {peer_errors!r}"
    expected = {
        "outer_resume": ["POST", "GET", "GET", "GET"],
        "eof_delta": ["POST", "GET", "GET"],
        "eof_empty": ["POST", "GET", "GET"],
        "discovery_503": ["POST", "GET"],
        "finite_integrity": ["POST"],
        "sse_integrity": ["POST", "GET"],
    }.get(fault, ["POST", "POST", "GET"])
    assert [call[0] for call in calls] == expected
    assert discoveries == (2 if fault == "discovery_503" else 1)
    assert all(
        path == ("/v1/hpke/tasks" if method == "POST" else "/v1/hpke/tasks/task-native") for method, path, _, _ in calls
    )
    posts = [call for call in calls if call[0] == "POST"]
    reads_seen = [call for call in calls if call[0] == "GET"]
    assert all(body == posts[0][3] and "last-event-id" not in headers for _, _, headers, body in posts)
    assert all(body == b"" for _, _, _, body in reads_seen)
    cursor = "3:1" if fault in {"outer_resume", "eof_delta"} else None
    assert [headers.get("last-event-id") for _, _, headers, _ in reads_seen] == [
        cursor if index else None for index in range(len(reads_seen))
    ]
    assert delivered == (
        [BridgeContentDeltaResponse(type="content.delta", delta="first", generation=1, sequence=0)]
        if fault in {"outer_resume", "eof_delta"}
        else []
    )


@pytest.mark.integration
async def test_real_v3_tls_boundary_reuses_discovery_per_service(  # noqa: PLR0915  # One TLS fixture and complete service exchanges.
    monkeypatch,
) -> None:
    """Real adapter reuses each service key, with platform-token auth and live SSE.

    The network endpoints include each service name; encrypted operations use
    /v1/hpke paths without that name. Discovery is leased per service, while
    issuance and both tunnels share the connector `make_connector` returns. The
    Task result carries no application checksum.
    """
    keypair = generate_key_pair()
    recipient_id = b"synthetic-key-1"
    server = Server(keypair.private_key, recipient_id)
    # The issuance key, fixed for the test. `endpoint` derives the same secret the
    # SDK did, from the client public key `platform_token` recorded.
    issuance_private = X25519PrivateKey.from_private_bytes(bytes.fromhex("02" * 32))
    issuance_public_hex = issuance_private.public_key().public_bytes_raw().hex()
    issued_psk_id = b""
    client_public_hex = ""
    ca = trustme.CA()
    cert = ca.issue_cert("localhost")
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    cert.configure_cert(server_ssl)
    client_ssl = ssl.create_default_context()
    ca.configure_trust(client_ssl)
    observed: list[tuple[str, str, dict[str, str], bytes]] = []
    outer_headers: list[dict[str, str]] = []
    calls: list[tuple[str, str]] = []
    release_stream = asyncio.Event()
    stream_done = asyncio.Event()

    async def endpoint(request: web.Request) -> web.StreamResponse:
        calls.append((request.method, request.path))
        outer_headers.append(dict(request.headers))
        if request.method == "GET":
            return web.Response(
                body=encode_key_record(recipient_id, server.public_key, 60), content_type=KEY_MEDIA_TYPE
            )
        raw = await request.read()
        start_length = server.stream_start_length(raw)
        assert start_length is not None
        preparsed = server.preparse_stream(raw[:start_length])
        # THE STUB IS THE PLATFORM, so it authenticates what it issued: the
        # identifier it minted below, and the key both sides derived.
        assert preparsed.psk_id == issued_psk_id
        opened = preparsed.authenticate(derive_psk(issuance_private, client_public_hex).encode()).admit(accepted=True)
        try:
            offset = start_length
            clear_body = bytearray()
            while offset < len(raw):
                consumed, record = opened.feed(raw, offset)
                assert consumed > 0
                offset += consumed
                if record is not None and record[0] == "data":
                    clear_body.extend(record[1])
            response_right = opened.finish_eof()
            try:
                logical = opened.head
                observed.append(
                    (logical.method.value, logical.path, {h.name: h.value for h in logical.headers}, bytes(clear_body))
                )
                if request.path == "/libraries/v1/hpke":
                    body = json.dumps({"libraries": []}).encode()
                    envelope = response_right.protect_response(
                        Response(200, (Header("content-type", "application/json"),), body)
                    )
                    return web.Response(body=envelope, content_type=RESPONSE_MEDIA_TYPE)
                if logical.path.endswith("/stop"):
                    body = json.dumps({"task_id": "task-stop-me-123456", "accepted_at": _DATE}).encode()
                    envelope = response_right.protect_response(
                        Response(202, (Header("content-type", "application/json"),), body)
                    )
                    return web.Response(body=envelope, content_type=RESPONSE_MEDIA_TYPE)
                if logical.method.value == "POST":
                    envelope = response_right.protect_response(Response(202, (), b""))
                    return web.Response(body=envelope, content_type=RESPONSE_MEDIA_TYPE)
                sealer, first = response_right.into_sealer(200, (Header("content-type", "text/event-stream"),))
                response = web.StreamResponse(status=200, headers={"Content-Type": RESPONSE_MEDIA_TYPE})
                await response.prepare(request)
                try:
                    await response.write(first)
                    await response.write(sealer.seal_sse_block(_completed_block()))
                    await release_stream.wait()
                    await response.write(sealer.finish())
                    await response.write_eof()
                    return response
                finally:
                    sealer.close()
                    stream_done.set()
            finally:
                response_right.close()
        finally:
            opened.close()

    async def platform_token(request: web.Request) -> web.Response:
        """Issue like the token service does: derive against the caller's ephemeral key.

        Records the identifier and the caller's public key so `endpoint` above can
        authenticate exactly what this handed out.
        """
        nonlocal issued_psk_id, client_public_hex
        body = await request.json()
        assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
        client_public_hex = body["client_public_key"]
        issued_psk_id = secrets.token_bytes(64)
        return web.json_response(
            {
                "psk_id": issued_psk_id.hex(),
                "issuer_public_key": issuance_public_hex,
                "identity": "agent:test-agent",
                "tenant_id": _TENANT,
                "assurance_level": "aal2",
                "valid_until": "2099-01-01T00:00:00Z",
            },
            status=201,
        )

    app = web.Application()
    app.router.add_route("POST", "/profile/v1/raw/platform-token", platform_token)
    app.router.add_route("*", "/http-bridge/v1/hpke", endpoint)
    app.router.add_route("*", "/libraries/v1/hpke", endpoint)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_ssl)
    await site.start()
    port = runner.addresses[0][1]
    real_source = DiscoveredEndpoint
    pools: list[aiohttp.TCPConnector] = []
    handed: list[object] = []

    def local_source(endpoint: str, **options: object) -> DiscoveredEndpoint:
        handed.append(options.get("connector"))
        return real_source(endpoint, **options)  # ty: ignore[invalid-argument-type]

    def one_pool() -> aiohttp.TCPConnector:
        # The loopback server presents a private CA, so the pool the transport
        # builds has to trust it. Patching the factory rather than the call keeps
        # the real issuance request, and counting what it returns is how this
        # test sees whether a second pool was ever created.
        pools.append(aiohttp.TCPConnector(ssl=client_ssl))
        return pools[-1]

    monkeypatch.setattr(transport_module, "DiscoveredEndpoint", local_source)
    monkeypatch.setattr(transport_module, "make_connector", one_pool)
    sdk = DualeAISDK(
        config=DualeAIConfig(endpoint=f"https://localhost:{port}", token=_TOKEN, tenant_id=_TENANT),
        auto_start=False,
    )
    try:
        assert (await sdk.libraries.list()).libraries == []
        assert (await sdk.libraries.list()).libraries == []
        tracer = TracerProvider().get_tracer("sdk-tls-test")
        with tracer.start_as_current_span("task") as span:
            trace_id = span.get_span_context().trace_id
            task = await sdk.submit_task("Synthetic action", capabilities=[], task_id="task-tls-0001")
            terminal = await asyncio.wait_for(task.task, timeout=5)
        assert terminal.type == "task.completed"
        assert not stream_done.is_set()  # Live DATA was available before END/outer EOF.
        release_stream.set()
        await asyncio.wait_for(stream_done.wait(), timeout=5)
        assert (await sdk.stop_task("task-stop-me-123456", "Synthetic stop")).task_id == "task-stop-me-123456"
    finally:
        release_stream.set()
        try:
            await sdk.cleanup()
        finally:
            await runner.cleanup()
            server.close()
    # ONE POOL, NOT ONE PER SERVICE. Both discovery sources were handed the very
    # connector the transport built, and nothing built a second one — so issuance
    # and both tunnels reached this origin over the same sockets and the same TLS
    # policy. The transport closes it, which a session given `connector_owner`
    # would otherwise have done first, under the sessions still using it.
    assert len(pools) == 1, "the SDK opened more than one connection pool"
    assert handed == [pools[0], pools[0]]
    assert pools[0].closed
    assert calls == [
        ("GET", "/libraries/v1/hpke"),
        ("POST", "/libraries/v1/hpke"),
        ("POST", "/libraries/v1/hpke"),
        ("GET", "/http-bridge/v1/hpke"),
        ("POST", "/http-bridge/v1/hpke"),
        ("POST", "/http-bridge/v1/hpke"),
        ("POST", "/http-bridge/v1/hpke"),
    ]
    assert [item[:2] for item in observed] == [
        ("GET", f"/v1/hpke/tenants/{_TENANT}"),
        ("GET", f"/v1/hpke/tenants/{_TENANT}"),
        ("POST", "/v1/hpke/tasks"),
        ("GET", "/v1/hpke/tasks/task-tls-0001"),
        ("POST", "/v1/hpke/tasks/task-stop-me-123456/stop"),
    ]
    assert all("authorization" not in headers for _, _, headers, _ in observed)
    assert observed[3][2]["accept"] == "text/event-stream"
    assert all(observed[index][2]["traceparent"].split("-")[1] == f"{trace_id:032x}" for index in (2, 3))
    submitted = json.loads(observed[2][3])
    assert (submitted["task_id"], submitted["objective"]) == ("task-tls-0001", "Synthetic action")
    assert all("authorization" not in {name.lower() for name in headers} for headers in outer_headers)
    assert all("traceparent" not in {name.lower() for name in headers} for headers in outer_headers)


@pytest.mark.integration
async def test_next_sends_its_literal_child_body_to_the_tls_peer(  # noqa: PLR0915 - the statements are one loopback TLS and hpke peer and the exchange it serves
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A continuation reaches a loopback TLS and hpke peer as its literal body.

    The peer issues the platform token, decrypts each Task submission, and completes each Task. The second
    submission carries the child's Task, parent, non-ASCII objective, deadline, response format and priority,
    and nothing else.
    """
    keypair = generate_key_pair()
    recipient_id = b"synthetic-key-1"
    server = Server(keypair.private_key, recipient_id)
    issuance_private = X25519PrivateKey.from_private_bytes(bytes.fromhex("02" * 32))
    issuance_public_hex = issuance_private.public_key().public_bytes_raw().hex()
    client_public_hex = ""
    ca = trustme.CA()
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("localhost").configure_cert(server_ssl)
    client_ssl = ssl.create_default_context()
    ca.configure_trust(client_ssl)
    submitted: list[bytes] = []

    async def endpoint(request: web.Request) -> web.Response:
        if request.method == "GET":
            return web.Response(
                body=encode_key_record(recipient_id, server.public_key, 60), content_type=KEY_MEDIA_TYPE
            )
        raw = await request.read()
        start_length = server.stream_start_length(raw)
        assert start_length is not None
        preparsed = server.preparse_stream(raw[:start_length])
        opened = preparsed.authenticate(derive_psk(issuance_private, client_public_hex).encode()).admit(accepted=True)
        try:
            offset, clear_body = start_length, bytearray()
            while offset < len(raw):
                consumed, record = opened.feed(raw, offset)
                assert consumed > 0
                offset += consumed
                if record is not None and record[0] == "data":
                    clear_body.extend(record[1])
            right = opened.finish_eof()
            try:
                if opened.head.method.value == "POST":
                    submitted.append(bytes(clear_body))
                    envelope = right.protect_response(Response(202, (), b""))
                    return web.Response(body=envelope, content_type=RESPONSE_MEDIA_TYPE)
                sealer, start = right.into_sealer(200, (Header("content-type", "text/event-stream"),))
                try:
                    wire = bytes(start) + sealer.seal_sse_block(_completed_block()) + sealer.finish()
                    return web.Response(body=wire, content_type=RESPONSE_MEDIA_TYPE)
                finally:
                    sealer.close()
            finally:
                right.close()
        finally:
            opened.close()

    async def platform_token(request: web.Request) -> web.Response:
        nonlocal client_public_hex
        client_public_hex = (await request.json())["client_public_key"]
        return web.json_response(
            {
                "psk_id": secrets.token_bytes(64).hex(),
                "issuer_public_key": issuance_public_hex,
                "identity": "agent:test-agent",
                "tenant_id": _TENANT,
                "assurance_level": "aal2",
                "valid_until": "2099-01-01T00:00:00Z",
            },
            status=201,
        )

    app = web.Application()
    app.router.add_route("POST", "/profile/v1/raw/platform-token", platform_token)
    app.router.add_route("*", "/http-bridge/v1/hpke", endpoint)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_ssl)
    await site.start()
    monkeypatch.setattr(transport_module, "make_connector", lambda: aiohttp.TCPConnector(ssl=client_ssl))
    sdk = DualeAISDK(
        config=DualeAIConfig(endpoint=f"https://localhost:{runner.addresses[0][1]}", token=_TOKEN, tenant_id=_TENANT),
        auto_start=False,
    )
    try:
        parent = await sdk.submit_task("Start the task", capabilities=[], task_id="parent-task-123")
        child = await parent.next(
            "Continue with é漢🙂",
            task_id="child-task",
            deadline=datetime(2026, 8, 3, 12, tzinfo=timezone.utc),
            response_format=PredefinedResponseFormat.json,
        )
        await child.task
    finally:
        try:
            await sdk.cleanup()
        finally:
            await runner.cleanup()
            server.close()

    [_, continuation] = submitted
    assert json.loads(continuation) == {
        "type": "continue",
        "task_id": "child-task",
        "priority": "standard",
        "parent_task_id": "parent-task-123",
        "objective": "Continue with é漢🙂",
        "routing_policy": {},
        "response_format": "json",
        "deadline": "2026-08-03T12:00:00Z",
    }


# ---------------------------------------------------------------------------
# A withdrawn credential is replaced under the caller, exactly once
# ---------------------------------------------------------------------------


def _refused_credential() -> TransportError:
    """An outer 400 that may indicate a refused platform token.

    Resolution happens before anything is decrypted, so the exchange ends at the
    outer HTTP layer if the identifier cannot resolve. Malformed and oversized
    requests share this status, so it does not establish the cause.
    """
    return TransportError("outer_status", "protected endpoint returned outer status 400", status_code=400)


async def _refusing_transport(
    monkeypatch: pytest.MonkeyPatch,
    first: Sequence[HPKEResponse | BaseException],
    replacement: Sequence[HPKEResponse | BaseException] = (),
) -> tuple[HTTPTransport, _FiniteSession, _FiniteSession, _HeldToken, list[bytes]]:
    """A connected transport whose tunnels can actually be rebuilt.

    A refused credential re-keys the tunnels, because `HPKEClientSession` binds
    the key when it is constructed. The cases below therefore have to stand in
    for the session class as well as the sessions: `keyed_with` records the
    identifier each rebuild was given, which is how a re-keyed tunnel is told
    apart from a reused one.
    """
    transport = HTTPTransport("https://api.example.test", _TOKEN, _TENANT)
    live = _FiniteSession(first)
    rebuilt = _FiniteSession(replacement)
    tokens = await _as_connected(transport, bridge=_FiniteSession([]), library=live)

    keyed_with: list[bytes] = []
    queue = [_FiniteSession([]), rebuilt]

    def _rebuild(_source: object, _psk: bytes, psk_id: bytes) -> _FiniteSession:
        keyed_with.append(psk_id)
        return queue.pop(0)

    monkeypatch.setattr(transport_module, "HPKEClientSession", _rebuild)
    return transport, live, rebuilt, tokens, keyed_with


@pytest.mark.unit
async def test_a_refused_credential_is_replaced_and_the_call_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One outer 400 can recover through a successful credential replacement.

    This case allows reissuance and supplies a successful replacement response.
    The SDK re-keys both tunnels and reissues the request. It does not establish
    why the first request failed; a repeated refusal or the reissuance floor can
    still leave the caller with an error.
    """
    transport, live, rebuilt, tokens, keyed_with = await _refusing_transport(
        monkeypatch,
        [_refused_credential()],
        [_response(200, {"libraries": []})],
    )

    result = await transport.list_libraries()

    assert result.libraries == []
    assert tokens.refusals == 1, "the withdrawn credential was reused"
    assert len(live.calls) == 1, "the refused tunnel was asked twice"
    assert len(rebuilt.calls) == 1, "the request was not replayed on the new tunnel"
    # BOTH tunnels re-keyed, and on the replacement. Leaving the Bridge on the
    # withdrawn credential would move the failure to the next Task instead.
    assert keyed_with == [_REPLACEMENT_TOKEN.psk_id, _REPLACEMENT_TOKEN.psk_id]


@pytest.mark.unit
async def test_a_credential_refused_twice_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One replacement, then the refusal is real and must not become a loop.

    A second fresh token would only turn a refusal into a slower refusal, and a
    client retrying an unresolvable identifier forever is how one revoked agent
    becomes load on its issuer.
    """
    transport, live, rebuilt, tokens, _keyed = await _refusing_transport(
        monkeypatch,
        [_refused_credential()],
        [_refused_credential()],
    )

    with pytest.raises(HTTPTransportConnectionError, match="Protected request failed"):
        await transport.list_libraries()

    assert tokens.refusals == 1, "the transport asked for a third credential"
    assert len(live.calls) == 1
    assert len(rebuilt.calls) == 1


@pytest.mark.unit
async def test_a_failure_that_is_not_a_refusal_never_touches_the_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A network error does not trigger the outer-400 replacement heuristic.

    Replacing on any other fault would discard a working credential on every
    network blip, mint a record for each one, and hide the real error behind a
    second attempt.
    """
    transport, live, _rebuilt, tokens, keyed_with = await _refusing_transport(
        monkeypatch,
        [TransportError("network_error", "connection reset")],
    )

    with pytest.raises(HTTPTransportConnectionError):
        await transport.list_libraries()

    assert tokens.refusals == 0
    assert len(live.calls) == 1
    assert keyed_with == [], "the tunnels were rebuilt for a fault that was not the credential"


# ---------------------------------------------------------------------------
# A retired tunnel stops holding its credential
# ---------------------------------------------------------------------------


_EXPIRED_TOKEN = PlatformToken(
    psk_id=b"\x33" * 64,
    psk=b"dualeai_" + b"2" * 64,
    valid_until=datetime(2020, 1, 1, tzinfo=timezone.utc),
)
"""An expired credential that must not be retained by an idle retired client."""


class _SwitchableTokens:
    """A credential owner whose held token the test replaces by hand.

    `PlatformTokenProvider` decides when a token is replaced, and its bands are
    proved in `test_platform_token_rotation.py`. What matters here is only what
    the transport does with the tunnels the replaced token leaves behind.
    """

    def __init__(self, token: PlatformToken) -> None:
        self.current = token

    async def get(self) -> PlatformToken:
        return self.current

    def invalidate(self) -> None:
        """Part of the owner interface `_refuse_held_token` calls; no case here refuses."""
        self.current = _REPLACEMENT_TOKEN


@asynccontextmanager
async def _real_tunnels(
    token: PlatformToken,
) -> AsyncIterator[tuple[HTTPTransport, _SwitchableTokens, list[HPKEClientSession]]]:
    """A transport `connect()` opened, whose tunnels are real `HPKEClientSession`s, each one recorded.

    Nothing reaches the network: a `DiscoveredEndpoint` fetches the service key
    only when a request needs it, and these cases send none. Real sessions are
    the point — the credential whose residency is under test is the one
    `hpke_http` binds at construction, not one a stub could pretend to hold.
    """
    transport = HTTPTransport("https://api.example.test", _TOKEN, _TENANT)
    tokens = _SwitchableTokens(token)
    sessions: list[HPKEClientSession] = []

    def _recorded(source: DiscoveredEndpoint, psk: bytes, psk_id: bytes) -> HPKEClientSession:
        session = HPKEClientSession(source, psk, psk_id)
        sessions.append(session)
        return session

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transport_module, "PlatformTokenProvider", lambda *_args: tokens)
        patch.setattr(transport_module, "HPKEClientSession", _recorded)
        try:
            await transport.connect()
            yield transport, tokens, sessions
        finally:
            await transport.disconnect()


@pytest.mark.unit
@pytest.mark.parametrize("token", [_EXPIRED_TOKEN, _STUB_TOKEN])
async def test_idle_retired_tunnels_close_at_replacement(token: PlatformToken) -> None:
    """A replaced client with no active response has no remaining lifetime."""
    async with _real_tunnels(token) as (transport, tokens, sessions):
        retired = list(sessions)
        assert len(retired) == 2

        tokens.current = _REPLACEMENT_TOKEN
        # Kept private: every request runs `_bind_tunnels` first, and a request would need the network.
        await transport._bind_tunnels()

        assert len(sessions) == 4, "the tunnels were not re-keyed at all"
        for session in retired:
            assert session.closed, "the retired tunnel was left open"


@dataclass
class _PausedResponse:
    started: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class _LifetimeEndpoint:
    transport: HTTPTransport
    tokens: _SwitchableTokens
    sessions: list[HPKEClientSession]
    streams: dict[str, _PausedResponse] = field(default_factory=dict)
    finite: _PausedResponse | None = None


@pytest.fixture
async def lifetime_endpoint(  # noqa: PLR0915  # One loopback TLS owner includes protocol handling and teardown.
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_LifetimeEndpoint]:
    """Pause real protected responses; credential scheduling is tested separately."""
    keypair = generate_key_pair()
    recipient_id = b"lifetime-key"
    server = Server(keypair.private_key, recipient_id)
    ca = trustme.CA()
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("localhost").configure_cert(server_ssl)
    client_ssl = ssl.create_default_context()
    ca.configure_trust(client_ssl)
    tokens = _SwitchableTokens(_STUB_TOKEN)
    sessions: list[HPKEClientSession] = []

    def client(source: DiscoveredEndpoint, psk: bytes, psk_id: bytes) -> HPKEClientSession:
        session = HPKEClientSession(source, psk, psk_id)
        sessions.append(session)
        return session

    monkeypatch.setattr(transport_module, "PlatformTokenProvider", lambda *_args: tokens)
    monkeypatch.setattr(transport_module, "HPKEClientSession", client)
    monkeypatch.setattr(transport_module, "make_connector", lambda: aiohttp.TCPConnector(ssl=client_ssl))

    async def endpoint(request: web.Request) -> web.StreamResponse:
        if request.method == "GET":
            return web.Response(
                body=encode_key_record(recipient_id, server.public_key, 60), content_type=KEY_MEDIA_TYPE
            )
        raw = await request.read()
        length = server.stream_start_length(raw)
        assert length is not None
        preparsed = server.preparse_stream(raw[:length])
        token = _STUB_TOKEN if preparsed.psk_id == _STUB_TOKEN.psk_id else _REPLACEMENT_TOKEN
        opened = preparsed.authenticate(token.psk).admit(accepted=True)
        try:
            offset = length
            while offset < len(raw):
                consumed, _record = opened.feed(raw, offset)
                assert consumed > 0
                offset += consumed
            right = opened.finish_eof()
            try:
                if request.path == "/libraries/v1/hpke":
                    pending, harness.finite = harness.finite, None
                    if pending is not None:
                        pending.started.set()
                        await pending.release.wait()
                    body = right.protect_response(Response(200, (), b'{"libraries": []}'))
                    return web.Response(body=body, content_type=RESPONSE_MEDIA_TYPE)
                if opened.head.method.value == "POST":
                    return web.Response(
                        body=right.protect_response(Response(202, (), b"")), content_type=RESPONSE_MEDIA_TYPE
                    )
                paused = harness.streams[opened.head.path.rsplit("/", 1)[-1]]
                sealer, first = right.into_sealer(200, (Header("content-type", "text/event-stream"),))
                response = web.StreamResponse(headers={"Content-Type": RESPONSE_MEDIA_TYPE})
                try:
                    await response.prepare(request)
                    await response.write(first)
                    await response.write(sealer.seal_sse_block(_delta_block("1:1", "first")))
                    paused.started.set()
                    await paused.release.wait()
                    await response.write(sealer.seal_sse_block(_completed_block("1:2")))
                    await response.write(sealer.finish())
                    await response.write_eof()
                except ConnectionResetError:
                    # Iterator close and cancellation intentionally disconnect the peer.
                    pass
                finally:
                    sealer.close()
                return response
            finally:
                right.close()
        finally:
            opened.close()

    app = web.Application()
    app.router.add_route("*", "/http-bridge/v1/hpke", endpoint)
    app.router.add_route("*", "/libraries/v1/hpke", endpoint)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_ssl)
    await site.start()
    transport = HTTPTransport(f"https://localhost:{runner.addresses[0][1]}", _TOKEN, _TENANT)
    harness = _LifetimeEndpoint(transport, tokens, sessions)
    try:
        await transport.connect()
        yield harness
    finally:
        for paused in harness.streams.values():
            paused.release.set()
        if harness.finite is not None:
            harness.finite.release.set()
        await transport.disconnect()
        await runner.cleanup()
        server.close()


@pytest.mark.integration
@pytest.mark.timeout(10)
@pytest.mark.parametrize("finish", ["complete", "close", "cancel"])
async def test_retired_tunnels_keep_admitted_streams_until_the_last_response_finishes(
    lifetime_endpoint: _LifetimeEndpoint, finish: str
) -> None:
    """Replacement and expiry do not revoke a stream that was already admitted."""
    harness = lifetime_endpoint
    with freeze_time("2098-12-31T23:59:00Z", real_asyncio=True) as clock:
        first, second = _PausedResponse(), _PausedResponse()
        harness.streams.update({"task-first-0001": first, "task-second-001": second})
        stream = harness.transport.run_task(_task_request("task-first-0001"))
        other = harness.transport.run_task(_task_request("task-second-001"))
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(stream.aclose)
            cleanup.push_async_callback(other.aclose)
            assert (await anext(stream)).id == "1:1"
            assert (await anext(other)).id == "1:1"
            retired = list(harness.sessions)
            harness.tokens.current = _REPLACEMENT_TOKEN._replace(valid_until=datetime(2100, 1, 1, tzinfo=timezone.utc))
            assert (await harness.transport.list_libraries()).libraries == []
            clock.move_to("2099-01-01T00:00:01Z")
            assert (await harness.transport.list_libraries()).libraries == []

            first.release.set()
            assert [event.id async for event in stream] == ["1:2"]
            assert [session.closed for session in retired] == [False, False]
            if finish == "complete":
                second.release.set()
                assert [event.id async for event in other] == ["1:2"]
            elif finish == "close":
                await other.aclose()
            else:
                waiting = asyncio.Event()

                async def consume() -> None:
                    waiting.set()
                    await anext(other)

                pending = asyncio.create_task(consume())
                await waiting.wait()
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            assert [session.closed for session in retired] == [True, True]
            assert harness.transport.is_connected


@pytest.mark.integration
@pytest.mark.timeout(10)
@pytest.mark.parametrize("cancel", [False, True])
async def test_retired_tunnels_close_after_a_pending_finite_request_settles(
    lifetime_endpoint: _LifetimeEndpoint, cancel: bool
) -> None:
    harness = lifetime_endpoint
    response = _PausedResponse()
    harness.finite = response
    pending = asyncio.create_task(harness.transport.list_libraries())
    try:
        await asyncio.wait_for(response.started.wait(), timeout=5)
        retired = list(harness.sessions)
        harness.tokens.current = _REPLACEMENT_TOKEN
        assert (await harness.transport.list_libraries()).libraries == []
        assert [session.closed for session in retired] == [False, False]
        if cancel:
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            response.release.set()
            assert (await pending).libraries == []
        assert [session.closed for session in retired] == [True, True]
        assert harness.transport.is_connected
    finally:
        response.release.set()
        if not pending.done():
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending


# ---------------------------------------------------------------------------
# An ambiguous outer 400 buys at most one issuance per floor
# ---------------------------------------------------------------------------


class _RefusingSession:
    """A tunnel that answers every request with the ambiguous outer 400."""

    def __init__(self, *, arrivals: int = 1) -> None:
        self.calls = 0
        self.closed = False
        self._arrivals = arrivals
        self._all_here = asyncio.Event()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        self.closed = True
        return False

    async def request(self, *_args: object, **_kwargs: object) -> HPKEResponse:
        self.calls += 1
        if self.calls >= self._arrivals:
            self._all_here.set()
        # Holds every caller until the whole burst has been refused, so the
        # concurrent case below is really concurrent: with no await here the
        # stubs would run one after another and never overlap.
        await self._all_here.wait()
        raise _refused_credential()


class _MonotonicClock:
    """A settable reading for `http_transport.monotonic`."""

    def __init__(self) -> None:
        self.at = 0.0

    def __call__(self) -> float:
        return self.at


async def _rebuilding_transport(
    monkeypatch: pytest.MonkeyPatch,
    library: object,
    rebuilds: list[object],
) -> tuple[HTTPTransport, list[bytes], _HeldToken]:
    """A connected transport that hands out `rebuilds` as its tunnels are re-keyed."""
    transport = HTTPTransport("https://api.example.test", _TOKEN, _TENANT)
    tokens = await _as_connected(transport, bridge=_FiniteSession([]), library=library)

    keyed_with: list[bytes] = []
    queue = list(rebuilds)

    def _rebuild(_source: object, _psk: bytes, psk_id: bytes) -> object:
        keyed_with.append(psk_id)
        return queue.pop(0)

    monkeypatch.setattr(transport_module, "HPKEClientSession", _rebuild)
    return transport, keyed_with, tokens


@pytest.mark.unit
async def test_a_repeated_non_credential_400_does_not_mint_a_token_per_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The outer 400 is ambiguous, so acting on it has to be bounded by time.

    `hpke_http`'s FastAPI middleware answers a malformed envelope, an over-limit
    body and a recipient key the client no longer shares with the same 400 and
    the byte-identical `b"invalid protected request"` a withdrawn credential
    gets, so nothing on the wire tells them apart. Without a floor a caller
    posting one oversized body per request burned one issuance, one record at
    the issuer and one full tunnel rebuild per request, in a loop no new token
    could break.
    """
    clock = _MonotonicClock()
    monkeypatch.setattr(transport_module, "monotonic", clock)
    transport, keyed_with, tokens = await _rebuilding_transport(
        monkeypatch,
        _RefusingSession(),
        [_FiniteSession([]), _RefusingSession(), _FiniteSession([]), _RefusingSession()],
    )

    # The refusal policy permits one replacement per minute. Use elapsed times
    # from that contract so a shorter production interval cannot move the oracle.
    for elapsed in (0.0, 1.0, 30.0, 59.999):
        clock.at = elapsed
        with pytest.raises(HTTPTransportConnectionError, match="Protected request failed"):
            await transport.list_libraries()

        assert tokens.refusals == 1, f"the ambiguous 400 minted another platform token after {elapsed}s"
        assert keyed_with == [_REPLACEMENT_TOKEN.psk_id] * 2, "the tunnels were rebuilt more than once"

    # A FLOOR, NOT A LATCH. A credential genuinely withdrawn later must still be
    # replaced, so the next refusal past the floor reissues exactly once more.
    clock.at = 60.0
    with pytest.raises(HTTPTransportConnectionError, match="Protected request failed"):
        await transport.list_libraries()

    assert tokens.refusals == 2
    assert len(keyed_with) == 4


@pytest.mark.unit
async def test_a_burst_refused_on_one_withdrawn_token_finishes_on_one_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The floor bounds issuance, never recovery.

    Eight requests in flight when a credential is withdrawn are all refused on
    it. Only the first may reissue; the other seven retry anyway, and the retry
    runs on the tunnel that one replacement already re-keyed. Raising inside the
    floor instead would fail seven requests a valid credential could serve.
    """
    monkeypatch.setattr(transport_module, "monotonic", _MonotonicClock())
    transport, keyed_with, tokens = await _rebuilding_transport(
        monkeypatch,
        _RefusingSession(arrivals=8),
        [_FiniteSession([]), _FiniteSession([_response(200, {"libraries": []})] * 8)],
    )

    results = await asyncio.gather(*(transport.list_libraries() for _ in range(8)))

    assert [result.libraries for result in results] == [[]] * 8
    assert tokens.refusals == 1, "a burst on one withdrawn token asked for more than one replacement"
    assert keyed_with == [_REPLACEMENT_TOKEN.psk_id] * 2


# ---------------------------------------------------------------------------
# One transient fault, one behaviour
# ---------------------------------------------------------------------------


@pytest.mark.unit
async def test_a_finite_request_survives_one_expired_discovery_lease() -> None:
    """A stream retries this fault, so a finite call must not hard-fail on it.

    `hpke_http` raises `discovery_expired` when a cached key record's lifetime
    ends between the check and the POST it was checked for — a window the next
    attempt refetches its way out of, which is why
    `test_task_replays_pre_start_post_but_never_retries_tampering` already pins
    the stream side. The fault never touches the credential: the lease caches a
    service's own HPKE key, which has nothing to do with the token we hold.
    """
    expired = TransportError("discovery_expired", "key lifetime ended before protected POST")
    transport, session = await _with_session([expired, _response(200, {"libraries": []})])

    assert (await transport.list_libraries()).libraries == []
    assert [call.method for call in session.calls] == ["GET", "GET"]
    assert _tokens_of(transport).refusals == 0, "an expired lease was mistaken for a refused credential"

    # One further attempt, not a loop: a lease that keeps ending reaches the caller.
    transport, session = await _with_session([expired, expired, expired])
    with pytest.raises(HTTPTransportConnectionError, match="Protected request failed"):
        await transport.list_libraries()
    assert len(session.calls) == 2
