"""A client whose Agent is a function of your test.

Only the network is replaced: the options, your functions and their checks, the live text, the check of the result and
the errors are the real ones.
"""

import asyncio
import errno
import inspect
import json
import os
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from concurrent.futures import Future
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http import HTTPStatus
from types import TracebackType
from typing import Annotated, Final, Literal, Never, TypeAlias
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, JsonValue, TypeAdapter
from pydantic_core import from_json, to_jsonable_python

from dualeai._failures import connection_lost, known_code, unreachable
from dualeai._wire import checked_request
from dualeai.context import TIMING, Contexts
from dualeai.events.client import TaskEnd, TaskStep
from dualeai.events.transport import Method, OutgoingRequest, Service, StorageAnswer, Target
from dualeai.models.bridge import (
    AgentRegistrationMessage,
    BridgeContentDeltaResponse,
    BridgeTaskCompletedResponse,
    BridgeTaskContinueRequest,
    BridgeTaskCreateRequest,
    BridgeTaskErrorResponse,
    BridgeTaskResult,
    BridgeTaskStoppedResponse,
    BridgeToolResultsRequest,
    BridgeToolResultSuccess,
    BridgeToolUseResponse,
)
from dualeai.models.library import (
    LibraryCreateRequest,
    LibraryDocumentCreateRequest,
    LibraryDocumentCreateResponse,
    LibraryDocumentPage,
    LibraryDocumentUploadPart,
    LibraryDocumentUploadRequest,
    LibraryDocumentUploadResponse,
    LibraryListResponse,
    LibraryPatchRequest,
    LibraryResponseDocumentStatus,
    LibraryWithRevision,
    PublicIndexedDocument,
)
from dualeai.models.problem_details import ProblemDetails
from dualeai.models.response_format import JsonSchemaResponseFormat, PredefinedResponseFormat
from dualeai.models.task_llm_cost import (
    TaskCostByCurrency,
    TaskListLLMCostQueryRequest,
    TaskListLLMCostResponse,
    TaskLLMCostEntry,
    TaskLLMCostFound,
    TaskLLMCostNotFound,
    TaskRef,
)
from dualeai.models.task_outcome import TaskOutcome, TaskStatus
from dualeai.models.task_stop import TaskStopAccepted, TaskStopRequest
from dualeai.sdk import DualeAISDK
from dualeai.types import ErrorCode

__all__ = ["MockFile", "MockTask", "create_mock_sdk"]

_TARGET: Final = Target(tenant_id="mock-tenant", agent_id="mock-agent")
_SHORT: Final = replace(
    TIMING,
    # The mock sends no sign of life: a silent Task stays silent.
    silence=timedelta.max,
    first_wait=timedelta(milliseconds=1),
    step=timedelta(milliseconds=1),
    close=timedelta(seconds=1),
)
"""Short waits: nothing is far, so a new try comes at once."""
_RETRYABLE: Final = (ErrorCode.llm_providers_unavailable, ErrorCode.parent_task_unavailable)
"""The failures after which a new Task with the same request can succeed. Nothing enforces this list."""
_REFUSALS: Final = (
    ErrorCode.billing_limit_exceeded,
    ErrorCode.parent_task_not_found,
    ErrorCode.parent_task_unavailable,
)
"""The failures that refuse a Task before it starts. Nothing enforces this list."""
_STATUSES: Final = {
    "task.completed": TaskStatus.completed,
    "task.error": TaskStatus.failed,
    "task.stopped": TaskStatus.stopped,
}
"""The status of a Task after each event that ends it."""

_NewTask: TypeAlias = BridgeTaskCreateRequest | BridgeTaskContinueRequest
_REQUEST: Final = TypeAdapter[_NewTask | BridgeToolResultsRequest](
    Annotated[_NewTask | BridgeToolResultsRequest, Field(discriminator="type")]
)
_ToolOutput: TypeAlias = str | dict[str, JsonValue]


# What a test uses


@dataclass(frozen=True, kw_only=True)
class MockFile:
    """A file that the request gives to the Agent."""

    filename: str
    description: str
    """Empty when the request gives none."""


@dataclass(frozen=True, kw_only=True)
class MockTask:
    """One Task, as the function that plays the Agent sees it."""

    task_id: str
    parent_task_id: str | None
    """The Task that this one continues, after `next()`. `None` after `ask()`."""
    objective: str
    files: tuple[MockFile, ...]
    _held: "_HeldTask" = field(repr=False, compare=False)
    _tasks: "_Tasks" = field(repr=False, compare=False)

    async def call_tool(self, name: str, inputs: Mapping[str, object]) -> str | dict[str, JsonValue]:
        """Call a function that is declared on this client, as the model does, and give what the model would read.

        A value that is not text or an object comes as `{"result": …}`. The inputs are checked first. When the function
        fails, this raises a `RuntimeError` whose text is what the model would read: the log has the whole error.
        """
        return await self._tasks.call(self._held, name, inputs)

    def write(self, text: str) -> None:
        """Add live text, for `stream_text()`. Does nothing unless the request says `streaming=True`."""
        if self._held.streaming and text != "":
            fields = {"type": "content.delta", "delta": text, "generation": 1, "sequence": len(self._held.events)}
            self._tasks.add(self._held, checked_request(BridgeContentDeltaResponse, fields, {"delta": "text"}))

    def add_llm_cost(self, currency: str, amount: Decimal) -> None:
        """Add to the cost that `llm_cost()` gives, such as `add_llm_cost("USD", Decimal("0.42"))`.

        Without it, `by_currency` is empty. It also works after the end of the Task, when the cost can still grow.
        """
        if not isinstance(amount, Decimal):
            raise TypeError('"amount" takes a Decimal, such as Decimal("0.42").')
        _cost_in(currency, amount)
        costs = self._held.llm_costs
        # Duale AI adds whole millionths.
        costs[currency] = round(costs.get(currency, Decimal(0)) + amount, 6)

    def fail(self, code: ErrorCode | str) -> Never:
        """End the Task as failed: `result()` raises a `TaskFailedError` with this code.

        Give a code that a Task can end with. `problem_details.status` is always 500 here.
        """
        self._tasks.end(self._held, _failure(code))

    def stop(self, cause: Literal["stop_request", "wallet_empty"], reason: str) -> Never:
        """End the Task as stopped: `result()` raises a `TaskStoppedError`."""
        self._tasks.end(self._held, _stopped(cause, reason))

    def disconnect(self) -> Never:
        """Lose the connection for good: every later call of this client raises a `DualeAIConnectionError`."""
        self._tasks.disconnect()


def create_mock_sdk(agent: Callable[[MockTask], object]) -> DualeAISDK:
    """Make a client whose Agent is your function. It needs no token and no network, and reads no setting.

    Your functions and the check of the result really run. Not checked here, because Duale AI does it: a plain JSON
    Schema, and permissions, such as the one on the path of a Library.

    `status()` and `llm_cost()` change at once. Test the other answers too: `None`, with an ID that no request used, and
    `"running"`, read before your function returns.

    Args:
        agent: Called once for each Task. It can be a `def` or an `async def`, and returns what the Agent answers: text,
            or a value of the type that the request gives as `result`. An error that it raises, such as the one of an
            `assert`, comes out of `result()` as it is. For a failure of Duale AI, it calls `task.fail()`, `task.stop()`
            or `task.disconnect()`.
    """
    tasks, libraries = _Tasks(agent), _Libraries()
    return DualeAISDK(Contexts(lambda: _MemoryTransport(tasks, libraries), _SHORT))


# What Duale AI says


@dataclass(frozen=True)
class _Answer:
    status: int
    headers: dict[str, str]
    blocks: AsyncIterator[bytes]
    """The events of a Task, or one whole body."""

    async def read(self) -> bytes:
        return b"".join([block async for block in self.blocks])

    def iter_sse(self) -> AsyncIterator[bytes]:
        return self.blocks


def _whole(status: HTTPStatus, body: BaseModel | None) -> _Answer:
    async def once() -> AsyncIterator[bytes]:
        if body is not None:
            yield body.model_dump_json().encode()

    return _Answer(status, {"content-type": "application/json"}, once())


def _refused(status: HTTPStatus, code: ErrorCode, detail: str) -> _Answer:
    return _whole(status, _problem(status, code, detail))


def _failure(code: ErrorCode | str) -> BridgeTaskErrorResponse:
    known = known_code(code)
    if not isinstance(known, ErrorCode):
        raise ValueError(f'Duale AI has no error code "{code}".')
    problem = _problem(HTTPStatus.INTERNAL_SERVER_ERROR, known, known.description or known.display_title)
    data = problem.model_copy(update={"retryable": known in _RETRYABLE})
    return BridgeTaskErrorResponse(type="task.error", timestamp=datetime.now(UTC), data=data)


def _stopped(cause: str, reason: str) -> BridgeTaskStoppedResponse:
    fields = {"type": "task.stopped", "timestamp": datetime.now(UTC), "cause": cause, "reason": reason}
    return checked_request(BridgeTaskStoppedResponse, fields, {})


def _problem(status: HTTPStatus, code: ErrorCode, detail: str) -> ProblemDetails:
    return ProblemDetails(title=code.display_title, status=status.value, detail=detail, error_code=code.value)


def _cost_in(currency: str, amount: Decimal) -> TaskCostByCurrency:
    """Give a cost without its categories, which the SDK does not read, or refuse what Duale AI never gives."""
    fields = {"currency": currency, "total_cost": float(amount), "categories": []}
    return checked_request(TaskCostByCurrency, fields, {"total_cost": "amount"})


def _written(value: object, what: str) -> JsonValue:
    """Give a value as the other side reads it: an object of a class becomes its fields, and a date becomes text."""
    try:
        # `round_trip` leaves out what a class computes, which its own check can refuse.
        plain = to_jsonable_python(value, by_alias=True, round_trip=True)
        return from_json(json.dumps(plain, allow_nan=False, ensure_ascii=False).encode())
    except ValueError as error:
        reason = str(error)
    raise TypeError(f"{what} what JSON cannot hold: {reason}.")


def _result_of(
    returned: object, response_format: PredefinedResponseFormat | JsonSchemaResponseFormat | None
) -> BridgeTaskResult:
    """Put what the function of the test returned in the form that the request asked for."""
    value = _written(returned, "The function of create_mock_sdk() returned")
    nothing = "The function of create_mock_sdk() returned nothing: return the result."
    if not isinstance(response_format, JsonSchemaResponseFormat):
        if isinstance(value, str):
            return BridgeTaskResult(completion=value, validated_data=None)
        raise TypeError(
            nothing
            if value is None
            else "The request asks for text, and the function of create_mock_sdk() returned something else: return a "
            'str, or give the request a type in "result".'
        )

    inner = _inner_schema(response_format.json_schema)
    # `None` is a result when its type takes it, and otherwise a `return` that was forgotten.
    if value is None and (inner is None or "null" not in json.dumps(response_format.json_schema)):
        raise TypeError(nothing)
    # A JSON Schema that the test wrote can have this one field too: its result is then whole already.
    whole = isinstance(value, dict) and list(value) == ["value"] and inner is not None and "type" in inner
    if inner is not None and not whole:
        value = {"value": value}
    if isinstance(value, dict):
        # Without the check of the model, which refuses a whole number that the SDK reads.
        return BridgeTaskResult.model_construct(completion=None, validated_data=value)
    # The text goes on as it is, and the check of the result refuses it.
    return BridgeTaskResult(completion=json.dumps(value), validated_data=None)


def _inner_schema(schema: Mapping[str, JsonValue]) -> dict[str, JsonValue] | None:
    """Give the schema of a result that is no object: the SDK asks for it in the field `value` of one."""
    fields = schema.get("properties")
    # A class with this one field has a title.
    if not isinstance(fields, dict) or list(fields) != ["value"] or "title" in schema:
        return None
    inner = fields["value"]
    return inner if isinstance(inner, dict) and schema.get("additionalProperties") is False else None


# The Tasks


class _TaskOver(BaseException):
    """Ends the function of the test with its Task. No `Exception`, so that an `except` of the function lets it pass."""


@dataclass
class _HeldTask:
    """What the request of a Task asked for, each event so far, and its LLM cost."""

    response_format: PredefinedResponseFormat | JsonSchemaResponseFormat | None
    streaming: bool
    started_at: datetime
    events: list[bytes] = field(default_factory=list)
    end: TaskEnd | None = None
    """The event that ended it."""
    llm_costs: dict[str, Decimal] = field(default_factory=dict)
    """By currency."""
    fault: tuple[BaseException, TracebackType | None] | None = None
    """What the function of the test raised: every later reading of the Task raises it."""

    @property
    def over(self) -> bool:
        """No event follows: the Task ended, or the function of the test raised."""
        return self.end is not None or self.fault is not None

    def outcome(self) -> TaskOutcome:
        """Give its status at once: Duale AI takes some seconds."""
        end = self.end
        code = ErrorCode(end.data.error_code) if isinstance(end, BridgeTaskErrorResponse) else None
        return TaskOutcome(
            status=TaskStatus.running if end is None else _STATUSES[end.type],
            public_error_code=code,
            started_at=None if code in _REFUSALS else self.started_at,
            ended_at=None if end is None else end.timestamp,
            # The SDK reads neither of these two.
            task_time_seconds=None,
            observed_at=datetime.now(UTC),
        )


class _Tasks:
    """The Tasks that Duale AI would hold. They outlive the event loop that asked for them."""

    def __init__(self, agent: Callable[[MockTask], object]) -> None:
        self._agent = agent
        self._tasks: dict[str, _HeldTask] = {}
        self._calls: dict[str, Future[_ToolOutput]] = {}
        """The calls that wait for an answer, by their ID. It can come from another thread, with its own event loop."""
        self._readers: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()
        self.offered: list[str] = []
        """The names of the declared functions."""
        self.lost = False

    # What the SDK asks

    def submit(self, request: _NewTask) -> _HeldTask | None:
        """Hold a new Task, and give it when its function must run.

        A known ID stays the first Task, even when the request changed.
        """
        if request.task_id in self._tasks:
            return None
        parent = self.known(request.parent_task_id) if isinstance(request, BridgeTaskContinueRequest) else None
        response_format, streaming = request.response_format, request.response_stream
        if parent is not None:
            response_format = response_format or parent.response_format
            streaming = parent.streaming if streaming is None else streaming
        held = self._tasks[request.task_id] = _HeldTask(response_format, bool(streaming), datetime.now(UTC))
        if parent is None and isinstance(request, BridgeTaskContinueRequest):
            # Duale AI accepts the request, then waits for the parent until the deadline.
            self.add(held, _failure(ErrorCode.parent_task_unavailable))
            return None
        return held

    def known(self, task_id: str) -> _HeldTask | None:
        """Give a Task, or raise what its function raised: the test is wrong, not the code that it tests."""
        held = self._tasks.get(task_id)
        if held is not None and held.fault is not None:
            _raise_fault(*held.fault)
        return held

    async def follow(self, task_id: str) -> AsyncGenerator[bytes, None]:
        """Give every event of a Task, then each new one. Waits for a Task that nobody asked for, as Duale AI does."""
        changed = asyncio.Event()
        reader = (asyncio.get_running_loop(), changed)
        self._readers.add(reader)
        given = 0
        try:
            while True:
                # Before the events are read: one that comes later ends the wait below.
                changed.clear()
                held = self._tasks.get(task_id)
                while held is not None and given < len(held.events):
                    given += 1
                    yield held.events[given - 1]
                if self.lost:
                    raise connection_lost(None)
                self.known(task_id)
                await changed.wait()
        finally:
            self._readers.discard(reader)

    def status(self, task_id: str) -> _Answer:
        """Give the status of a Task."""
        held = self.known(task_id)
        if held is None:
            return _refused(HTTPStatus.NOT_FOUND, ErrorCode.not_found, "Nothing is recorded for this Task")
        return _whole(HTTPStatus.OK, held.outcome())

    def llm_costs(self, request: TaskListLLMCostQueryRequest) -> _Answer:
        """Give the LLM cost of each Task that the request names. One that never started has none."""

        def entry(task: TaskRef) -> TaskLLMCostEntry:
            held = self.known(task.task_id)
            if held is None or held.outcome().started_at is None:
                return TaskLLMCostNotFound(result="not_found", task=task)
            costs = [_cost_in(currency, amount) for currency, amount in sorted(held.llm_costs.items())]
            return TaskLLMCostFound(result="found", task=task, cost_by_currency=costs)

        return _whole(HTTPStatus.OK, TaskListLLMCostResponse(tasks=[entry(task) for task in request.tasks]))

    def stop(self, task_id: str, reason: str) -> TaskStopAccepted:
        """Stop a Task that has not ended. Says nothing of the others, as Duale AI does."""
        held = self.known(task_id)
        if held is not None and not held.over:
            self.add(held, _stopped("stop_request", reason))
        return TaskStopAccepted(task_id=task_id, accepted_at=datetime.now(UTC))

    def answer(self, request: BridgeToolResultsRequest) -> None:
        """Give the answer of a function to the call that waits for it."""
        for result in request.tool_results:
            call = self._calls.pop(result.tool_call_id, None)
            # The function of the test can give up a call.
            if call is None or call.done():
                continue
            if isinstance(result, BridgeToolResultSuccess):
                call.set_result(result.output)
            else:
                call.set_exception(RuntimeError(result.message))

    # What the function of the test does

    async def play(self, held: _HeldTask, request: _NewTask) -> None:
        """Run the function of the test, and end the Task as it says."""
        try:
            returned = self._agent(
                MockTask(
                    task_id=request.task_id,
                    parent_task_id=request.parent_task_id if isinstance(request, BridgeTaskContinueRequest) else None,
                    objective=request.objective,
                    files=tuple(
                        MockFile(filename=one.filename, description=one.description)
                        for one in request.attachments or ()
                    ),
                    _held=held,
                    _tasks=self,
                )
            )
            if inspect.isawaitable(returned):
                returned = await returned
            result = _result_of(returned, held.response_format)
            self.end(
                held, BridgeTaskCompletedResponse(type="task.completed", timestamp=datetime.now(UTC), result=result)
            )
        except _TaskOver:
            return
        except asyncio.CancelledError:
            self._break(
                held,
                RuntimeError(
                    "The function of create_mock_sdk() was cancelled before its Task ended. asyncio.run() cancels all "
                    "that still runs when it ends: call ask() and result() inside the same one."
                ),
            )
            raise
        except BaseException as error:  # noqa: BLE001 -- such as `pytest.fail()`, which raises no `Exception`
            self._break(held, error)

    async def call(self, held: _HeldTask, name: str, inputs: Mapping[str, object]) -> _ToolOutput:
        """Ask the SDK for a call, and wait for its answer."""
        if name not in self.offered:
            others = f" Declared: {', '.join(self.offered)}." if self.offered else ""
            raise ValueError(
                f'No function "{name}" is declared on this mock: declare your functions in one function that receives '
                f"the client.{others}"
            )
        now, call_id = datetime.now(UTC), str(uuid4())
        fields = {
            "type": "tool.use",
            "timestamp": now,
            "tool_call_id": call_id,
            "name": name,
            "input": _written(inputs, '"inputs" has'),
            # Far away: the SDK ends the function at the time limit of its declaration.
            "deadline_at": now + timedelta(days=1),
        }
        use = checked_request(BridgeToolUseResponse, fields, {"input": "inputs"})
        answer = self._calls[call_id] = Future()
        self.add(held, use)
        return await asyncio.wrap_future(answer)

    def add(self, held: _HeldTask, event: TaskEnd | TaskStep) -> None:
        """Give an event to every reader of the Task. After its end, this ends a function that goes on."""
        if held.over:
            raise _TaskOver("This Task is over.")
        number, data = len(held.events) + 1, event.model_dump_json()
        if isinstance(event, TaskEnd):
            held.end = event
        held.events.append(f"id: {number}:1\nevent: {event.type}\ndata: {data}\n\n".encode())
        self._tell()

    def end(self, held: _HeldTask, event: TaskEnd) -> Never:
        """End the Task, and the function with it."""
        self.add(held, event)
        raise _TaskOver("This Task is over.")

    def disconnect(self) -> Never:
        """Answer nothing any more."""
        self.lost = True
        self._tell()
        raise _TaskOver("The connection is lost.")

    def _break(self, held: _HeldTask, error: BaseException) -> None:
        if not held.over:
            held.fault = (error, error.__traceback__)
            self._tell()

    def _tell(self) -> None:
        for loop, changed in list(self._readers):
            # An event loop can be closed while something still reads in it.
            if not loop.is_closed():
                loop.call_soon_threadsafe(changed.set)


def _raise_fault(error: BaseException, trace: TracebackType | None) -> Never:
    """Raise what the function of the test raised, with its own lines. Each reading would add some otherwise."""

    def seen(reader: asyncio.Task[object]) -> None:
        if not reader.cancelled():
            reader.exception()

    reader = asyncio.current_task()
    if reader is not None:
        # The reader that serves the functions is a task that nobody waits for: asyncio would report this error there
        # too, long after the test.
        reader.add_done_callback(seen)
    raise error.with_traceback(trace)


# The Libraries


@dataclass
class _HeldLibrary:
    library: LibraryWithRevision
    documents: dict[str, PublicIndexedDocument] = field(default_factory=dict)


class _Libraries:
    """The Libraries that Duale AI would hold, without the bytes of the files."""

    def __init__(self) -> None:
        self._held: dict[str, _HeldLibrary] = {}

    def answer(self, asked: OutgoingRequest) -> _Answer:
        """Answer a request, whose path begins with the Tenant."""
        url, body = urlsplit(asked.path), asked.body or b""
        match asked.method, url.path.split("/")[5:]:
            case "GET", []:
                # Duale AI gives the newest first.
                libraries = [held.library for held in reversed(self._held.values())]
                answer = _whole(HTTPStatus.OK, LibraryListResponse(libraries=libraries))
            case "POST", []:
                answer = _whole(HTTPStatus.CREATED, self._created(LibraryCreateRequest.model_validate_json(body).path))
            case "POST", ["document-uploads"]:
                size = LibraryDocumentUploadRequest.model_validate_json(body).size_bytes
                answer = _whole(HTTPStatus.CREATED, _upload_of(size))
            case _, [library_id, *_] if library_id not in self._held:
                answer = _refused(HTTPStatus.NOT_FOUND, ErrorCode.not_found, "Library not found")
            case method, [library_id]:
                answer = _on_library(self._held[library_id], method, body)
            case "GET", [library_id, "documents"]:
                query = {name: values[-1] for name, values in parse_qs(url.query).items()}
                answer = _whole(HTTPStatus.OK, _page_of(self._held[library_id], query))
            case "POST", [library_id, "documents"]:
                sent = LibraryDocumentCreateRequest.model_validate_json(body)
                answer = _whole(HTTPStatus.ACCEPTED, _added(self._held[library_id], sent))
            case method, steps:
                answer = _on_document(self._held[steps[0]], method, steps[-1])
        return answer

    def _created(self, path: str) -> LibraryWithRevision:
        """Give the Library that has this path, or a new one."""
        for held in self._held.values():
            if held.library.path == path:
                return held.library
        now, text = datetime.now(UTC), str(uuid4())
        library = LibraryWithRevision(
            # The ID of a Library is a UUID of version 7, which Python makes since 3.14 only.
            id=UUID(f"{text[:14]}7{text[15:]}"),
            path=path,
            tags={},
            updated_by=f"service_account:{_TARGET.agent_id}",
            updated_at=now,
            created_at=now,
            deleted_at=None,
        )
        self._held[str(library.id)] = _HeldLibrary(library)
        return library


def _on_library(held: _HeldLibrary, method: Method, body: bytes) -> _Answer:
    if method == "DELETE":
        return _refused(HTTPStatus.FORBIDDEN, ErrorCode.authorization_failed, "Only a person can delete a Library")
    if method == "PATCH":
        change = LibraryPatchRequest.model_validate_json(body)
        given = {name: value for name, value in change if name in change.model_fields_set}
        held.library = held.library.model_copy(update={**given, "updated_at": datetime.now(UTC)})
    return _whole(HTTPStatus.OK, held.library)


def _on_document(held: _HeldLibrary, method: Method, document_id: str) -> _Answer:
    if method == "DELETE":
        held.documents.pop(document_id, None)
        return _whole(HTTPStatus.NO_CONTENT, None)
    document = held.documents.get(document_id)
    if document is None:
        return _refused(HTTPStatus.NOT_FOUND, ErrorCode.not_found, "Document not found")
    return _whole(HTTPStatus.OK, document)


def _upload_of(size: int) -> LibraryDocumentUploadResponse:
    until = datetime.now(UTC) + timedelta(hours=1)
    part = {"part_number": 1, "upload_url": "https://mock.invalid/part", "offset": 0, "length": size}
    return LibraryDocumentUploadResponse(
        upload_id=uuid4(),
        parts=[LibraryDocumentUploadPart.model_validate(part)],
        expires_at=until,
        parts_expires_at=until,
    )


def _added(held: _HeldLibrary, sent: LibraryDocumentCreateRequest) -> LibraryDocumentCreateResponse:
    """Add a document that is readable at once: nothing reads its bytes."""
    library_id, document_id = held.library.id, uuid4()
    held.documents[str(document_id)] = PublicIndexedDocument(
        document_id=document_id,
        library_id=library_id,
        filename=sent.filename,
        description=sent.description,
        content_type=None,
        size_bytes=sent.size_bytes,
        page_count=None,
        created_at=datetime.now(UTC),
        deleted_at=None,
        status=LibraryResponseDocumentStatus.ready,
        progress_pct=100,
        failure=None,
        tags=sent.tags or {},
    )
    return LibraryDocumentCreateResponse(
        document_id=document_id,
        library_id=library_id,
        status="queued",
        location=f"/v1/hpke/tenants/{_TARGET.tenant_id}/{library_id}/documents/{document_id}",
    )


def _page_of(held: _HeldLibrary, query: Mapping[str, str]) -> LibraryDocumentPage:
    cursor, ids = query.get("cursor"), list(held.documents)
    start = ids.index(cursor) + 1 if cursor in ids else 0
    end = start + int(query.get("limit", 100))
    return LibraryDocumentPage(
        documents=[held.documents[one] for one in ids[start:end]], next_cursor=ids[end - 1] if end < len(ids) else None
    )


# The way out


class _MemoryTransport:
    """Answers from memory what Duale AI answers from the network. Each event loop has its own, as with the real one."""

    def __init__(self, tasks: _Tasks, libraries: _Libraries) -> None:
        self._tasks = tasks
        self._libraries = libraries
        self._plays: set[asyncio.Task[None]] = set()

    @asynccontextmanager
    async def send(
        self, service: Service, request: Callable[[Target], OutgoingRequest]
    ) -> AsyncGenerator[_Answer, None]:
        asked = request(_TARGET)
        sent = _REQUEST.validate_json(asked.body or b"") if asked.path == _TARGET.tasks_path else None
        if self._tasks.lost:
            loss = unreachable(os.strerror(errno.ECONNREFUSED))
            # The connection never comes back. The answer of a function would be tried until the time limit of its call,
            # and close() waits for it.
            loss.retryable = not isinstance(sent, BridgeToolResultsRequest)
            raise loss
        if service == "libraries":
            yield self._libraries.answer(asked)
        elif service == "analytics" and asked.method == "POST":
            yield self._tasks.llm_costs(TaskListLLMCostQueryRequest.model_validate_json(asked.body or b""))
        elif service == "analytics":
            # `…/tasks/<ID>/status`
            yield self._tasks.status(urlsplit(asked.path).path.split("/")[-2])
        elif sent is not None:
            await self._take(sent)
            yield _whole(HTTPStatus.ACCEPTED, None)
        elif asked.path.startswith(f"{_TARGET.tasks_path}/"):
            task_id = asked.path.removeprefix(f"{_TARGET.tasks_path}/").partition("/")[0]
            if asked.method == "GET":
                async with aclosing(self._tasks.follow(task_id)) as events:
                    yield _Answer(HTTPStatus.OK, {"content-type": "text/event-stream"}, events)
            else:
                stop = TaskStopRequest.model_validate_json(asked.body or b"")
                yield _whole(HTTPStatus.ACCEPTED, self._tasks.stop(task_id, stop.reason))
        else:
            offer = AgentRegistrationMessage.model_validate_json(asked.body or b"")
            self._tasks.offered = [one.tool.name for one in offer.tools]
            yield _whole(HTTPStatus.ACCEPTED, None)

    async def _take(self, request: _NewTask | BridgeToolResultsRequest) -> None:
        """Take a new Task, or the answer of a function."""
        if isinstance(request, BridgeToolResultsRequest):
            self._tasks.answer(request)
            return
        held = self._tasks.submit(request)
        if held is not None:
            play = asyncio.create_task(
                self._tasks.play(held, request), name=f"dualeai: playing the Agent of Task {request.task_id}"
            )
            self._plays.add(play)
            play.add_done_callback(self._plays.discard)
            # A function that waits for nothing ends here: its Task can then be read in another asyncio.run().
            await asyncio.sleep(0)

    async def put(self, url: str, size: int, pieces: AsyncIterator[bytes]) -> StorageAnswer:  # noqa: ARG002 -- the names of `Transport`
        # Read as the real one does, so that a file that changes meanwhile is refused here too.
        async for _ in pieces:
            pass
        return StorageAnswer(HTTPStatus.OK, '"mock"', b"")

    def now(self) -> datetime:
        return datetime.now(UTC)

    async def close(self) -> None:
        """End the functions that still play an Agent: nobody can read their Tasks any more."""
        for play in self._plays:
            play.cancel()
        if self._plays:
            await asyncio.wait(self._plays, timeout=_SHORT.close.total_seconds())
