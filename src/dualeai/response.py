"""One Task: it is handed over, read, continued and stopped."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import cache
from typing import Final, Generic, Literal, TypeAlias, overload
from uuid import uuid4

from pydantic import JsonValue, TypeAdapter, ValidationError
from typing_extensions import TypeForm, TypeVar

from dualeai._failures import REFUSED, can_be_running, task_failure, task_stop
from dualeai._wire import checked_request, read_wire_model, unreadable
from dualeai.attachments import attach_files
from dualeai.context import Contexts
from dualeai.events.client import CHECK_THE_AGENT, TaskEnd, TaskStep, call, follow_task, log_end, nothing
from dualeai.events.text import text_steps
from dualeai.events.transport import OutgoingRequest, Target
from dualeai.exceptions import BusinessError, DualeAIAuthError, DualeAIConnectionError
from dualeai.models.bridge import (
    BridgeTaskCompletedResponse,
    BridgeTaskContinueRequest,
    BridgeTaskCreateRequest,
    BridgeTaskErrorResponse,
)
from dualeai.models.task_id import TaskId
from dualeai.models.task_llm_cost import (
    TaskListLLMCostQueryRequest,
    TaskListLLMCostResponse,
    TaskLLMCostForbidden,
    TaskLLMCostNotFound,
    TaskRef,
)
from dualeai.models.task_outcome import TaskOutcome as WireOutcome
from dualeai.models.task_stop import TaskStopAccepted as WireStopAccepted
from dualeai.models.task_stop import TaskStopRequest
from dualeai.page_response import TaskPage, task_page
from dualeai.result_schema import ResultReader, result_reader
from dualeai.tools.host import ToolHost
from dualeai.types import (
    ErrorCode,
    FileInput,
    PriorityClass,
    ResultWord,
    RoutingPolicy,
    TaskLLMCost,
    TaskOutcome,
    TaskStopAccepted,
)

log = logging.getLogger("dualeai")
T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True, default=str)

Priority: TypeAlias = PriorityClass | Literal["standard", "fast"]

_DEFAULT_DEADLINE: Final = timedelta(minutes=30)
_OPTIONS: Final = {"routing_policy": "routing", "response_stream": "streaming"}
"""The option that a field of the request comes from, when its name differs."""


@dataclass(frozen=True)
class Shared:
    """What every Task of one client shares."""

    contexts: Contexts
    tools: ToolHost


async def hand_over(
    shared: Shared,
    parent_task_id: str | None,
    objective: str,
    reader: ResultReader[object],
    *,
    task_id: str | None,
    deadline: datetime | None,
    priority: Priority | None,
    routing: RoutingPolicy | None,
    files: Sequence[FileInput] | None,
    streaming: bool | None,
) -> "AgentResponse[object]":
    """Do `ask()`, or `next()` when there is a parent. Returns once Duale AI has accepted the Task.

    `None` is an option that was left out.
    """
    name = "ask()" if parent_task_id is None else "next()"
    task_id = str(uuid4()) if task_id is None else checked_task_id(name, task_id)
    if task_id == parent_task_id:
        raise ValueError('next() takes a "task_id" of its own, not the one of the Task that it continues.')
    fields: dict[str, object] = {
        "type": "create" if parent_task_id is None else "continue",
        "parent_task_id": parent_task_id,
        "task_id": task_id,
        "objective": objective,
        "priority": priority,
        "routing_policy": _checked_routing(routing),
        "response_format": reader.response_format,
        "response_stream": streaming,
        "deadline": _checked_deadline(deadline),
    }
    # Before a file leaves.
    _written(fields)

    context = await shared.contexts.current(task_id=task_id)
    if files is not None:
        fields["attachments"] = await attach_files(context, task_id, files)
    await shared.tools.offer(context, task_id)
    # Written again, since the default deadline is counted from here: sending the files can take minutes.
    body = _written(fields)
    try:
        # The Task ID makes two sendings one Task.
        await call(
            context,
            "http-bridge",
            lambda target: OutgoingRequest("POST", target.tasks_path, body, None),
            read=nothing,
            task_id=task_id,
            patient=False,
        )
    except asyncio.CancelledError as gone:
        gone.add_note(can_be_running(task_id))
        raise
    except DualeAIConnectionError as error:
        # Otherwise it was refused, or never taken: no Task can be running.
        if error.retryable and error.code != ErrorCode.rate_limit_exceeded:
            error.args = (f"{error} {can_be_running(task_id)}",)
        raise
    log.info("Task %s was accepted.", task_id, extra={"task_id": task_id})
    # This call can end while the SDK closes: a function that starts then would be cut in the middle.
    if not shared.contexts.refused:
        shared.tools.serve(context, task_id)
    return AgentResponse(shared, task_id, reader)


def _written(fields: Mapping[str, object]) -> bytes:
    """Write the request, or refuse what Duale AI would refuse."""
    # `None` is an option that was left out. An objective is never left out: the check names it.
    given = {name: value for name, value in fields.items() if value is not None or name == "objective"}
    given.setdefault("deadline", datetime.now(UTC) + _DEFAULT_DEADLINE)
    model = BridgeTaskCreateRequest if given["type"] == "create" else BridgeTaskContinueRequest
    return checked_request(model, given, _OPTIONS).model_dump_json(by_alias=True, exclude_unset=True).encode()


def _checked_deadline(deadline: object) -> datetime | None:
    if deadline is None:
        return None
    takes = '"deadline" takes a date with its time zone, such as datetime.now(UTC) + timedelta(minutes=10).'
    if not isinstance(deadline, datetime):
        raise TypeError(takes)
    if deadline.utcoffset() is None:
        raise ValueError(takes)
    return deadline.astimezone(UTC)


def _checked_routing(routing: object) -> dict[str, object]:
    if routing is None:
        return {}
    if not isinstance(routing, Mapping):
        raise TypeError('"routing" takes a RoutingPolicy, such as RoutingPolicy(target_accuracy=0.9).')
    known = RoutingPolicy.__annotations__
    wishes: dict[str, object] = {}
    for name, value in routing.items():
        if name not in known:
            raise TypeError(f'"routing" has no "{name}". It takes {", ".join(known)}.')
        # The model takes a list alone.
        wishes[name] = list(value) if isinstance(value, Sequence) and not isinstance(value, str) else value
    return wishes


@cache
def _task_id_rule() -> tuple[TypeAdapter[str], str]:
    rule = TypeAdapter[str](TaskId)
    schema = rule.json_schema()
    return rule, f'{schema["minLength"]} to {schema["maxLength"]} letters, digits, "_" or "-"'


def checked_task_id(name: str, task_id: object) -> str:
    """Give the ID, or the whole rule in one sentence, wherever the ID is given."""
    rule, takes = _task_id_rule()
    try:
        return rule.validate_python(task_id)
    except ValidationError:
        kind = ValueError if isinstance(task_id, str) else TypeError
    raise kind(f'{name} takes a "task_id" of {takes}.')


class AgentResponse(Generic[T_co]):
    """One Task. It holds an ID, not a connection.

    Read it as many times as you want: its result for 30 days, its status and its cost for a year.
    """

    def __init__(self, shared: Shared, task_id: str, reader: ResultReader[T_co]) -> None:
        self.task_id = task_id
        self._shared = shared
        self._reader = reader

    def __repr__(self) -> str:
        """Print what opens this Task again."""
        return f"sdk.open_task({self.task_id!r})"

    async def result(self) -> T_co:
        """Wait for the end of the Task and give its result.

        With a wrong ID, such as the ID of another Agent's Task, or after 30 days, it waits without an error:
        `asyncio.timeout()` around it ends the wait, never the Task. Raises a `TaskFailedError`, a `TaskStoppedError`,
        or a `ResultValidationError` when the result does not have the type that was asked for. A
        `DualeAIConnectionError` says nothing of the Task: call it again.
        """
        context = await self._shared.contexts.current(task_id=self.task_id)
        try:
            end = await follow_task(context, self.task_id, _skip, patient=False)
        except asyncio.CancelledError as gone:
            gone.add_note(f"The Task goes on: {self!r} reads it or stops it.")
            raise
        return self._read(end)

    async def status(self) -> TaskOutcome | None:
        """Give the status of the Task, without waiting for its end.

        `None` when nothing is recorded: the Task was just sent, it waits to start, its ID is wrong, or it is more than
        a year old. After `result()` returned, this can still give `None` or say `"running"` for some seconds. To wait
        for the end, call `result()`.

        A Task that failed or stopped raises nothing here. Without the permission to read it, this raises a
        `DualeAIAuthError`. When Duale AI does not answer, it raises a `DualeAIConnectionError` after several tries,
        which can take minutes: `asyncio.timeout()` around the call limits them. With a limit of some seconds, that is a
        `TimeoutError` instead.

        A Task ID used again after 30 days gives the earlier Task until the new one is recorded: `started_at` tells them
        apart.
        """
        try:
            outcome = await call(
                await self._shared.contexts.current(task_id=self.task_id),
                "analytics",
                lambda target: OutgoingRequest(
                    "GET",
                    f"/v1/hpke/agents/{target.agent_id}/tasks/{self.task_id}/status?tenant_id={target.tenant_id}",
                    None,
                    None,
                ),
                read=lambda data: read_wire_model(WireOutcome, data, "the answer to status()"),
                task_id=self.task_id,
                patient=False,
            )
        except BusinessError as error:
            if error.code == ErrorCode.not_found:
                return None
            raise
        # The words are given as `str`: a printed enum would name a class that is not public.
        return TaskOutcome(
            status=str(outcome.status),
            error_code=None if outcome.public_error_code is None else str(outcome.public_error_code),
            started_at=outcome.started_at,
            ended_at=outcome.ended_at,
        )

    async def llm_cost(self) -> TaskLLMCost | None:
        """Estimate what your model providers charge for the Task, at the prices of your Model Routes.

        It covers the Task's work, its safety checks, and what the Agent's memory brings into the Task and learns from
        it. It is not what Duale AI charges.

        The amount can still grow after the Task ends, while the memory learns from it: read it again later, before you
        store or invoice it. A `next()` is a Task of its own, with its own cost.

        `None` when `status()` gives it, which can last some seconds after `result()` returned, and for a Task refused
        before it started. A Task ID used again after 30 days gives the earlier Task's cost until the start of the new
        one is recorded.

        Raises as `status()` does, and `asyncio.timeout()` limits it too.
        """
        what = "the answer to llm_cost()"

        def request(target: Target) -> OutgoingRequest:
            asked = TaskRef(agent_id=target.agent_id, task_id=self.task_id)
            body = TaskListLLMCostQueryRequest(tasks=[asked]).model_dump_json().encode()
            return OutgoingRequest("POST", f"/v1/hpke/metrics/tenant/{target.tenant_id}/task-llm-costs", body, None)

        def read(data: bytes) -> TaskLLMCost | None:
            entries = read_wire_model(TaskListLLMCostResponse, data, what).tasks
            if [entry.task.task_id for entry in entries] != [self.task_id]:
                raise unreadable(f"{what} is not about this one Task")
            [entry] = entries
            if isinstance(entry, TaskLLMCostNotFound):
                return None
            if isinstance(entry, TaskLLMCostForbidden):
                raise DualeAIAuthError(
                    f"{REFUSED} {CHECK_THE_AGENT}",
                    code=ErrorCode.authorization_failed,
                )
            # `str` gives back the amount that Duale AI wrote: the number holds only the nearest binary fraction.
            return TaskLLMCost(
                by_currency={one.currency: Decimal(str(one.total_cost)) for one in entry.cost_by_currency}
            )

        context = await self._shared.contexts.current(task_id=self.task_id)
        return await call(context, "analytics", request, read=read, task_id=self.task_id, patient=False)

    def stream_text(self) -> AsyncGenerator[str, None]:
        """Give the whole text so far, each time it changes: show it in place of the one before.

        The text grows when the request says `streaming=True` and the model can stream. Otherwise, only the final text
        comes. The last one is always the final text, or the loop raises as `result()` does. With a type or a schema as
        `result`, there is no text, and this raises a `TypeError`.
        """
        if not self._reader.is_text:
            raise TypeError("This Task gives data, not text: call result().")
        return self._texts()

    async def _texts(self) -> AsyncGenerator[str, None]:
        context = await self._shared.contexts.current(task_id=self.task_id)
        shown: str | None = None
        async with aclosing(text_steps(context, self.task_id, quiet=None)) as steps:
            async for step in steps:
                if isinstance(step, str):
                    shown = step
                    yield step
                elif step is not None:
                    text = str(self._read(step))
                    if text != shown:
                        yield text

    def to_sse(self) -> TaskPage:
        """Pass the Task on to a page, which reads it with `EventSource`: check first that the visitor may read it.

        Each message is JSON: the whole text so far, or the checked result when the Task gives data. Then comes an event
        named `done`, with `{"status": "completed"}`, `"stopped"` or `"failed"`: close the `EventSource` there, or it
        starts again.
        """
        return task_page(self._shared.contexts, self.task_id, self._reader, self._read)

    async def stop(self, reason: str) -> TaskStopAccepted:
        """Ask Duale AI to end the Task. `reason` has 1 to 500 characters.

        The answer does not say that the Task stopped: `result()` does, with a `TaskStoppedError`.
        """
        body = checked_request(TaskStopRequest, {"reason": reason}, {}).model_dump_json().encode()
        accepted = await call(
            await self._shared.contexts.current(task_id=self.task_id),
            "http-bridge",
            lambda target: OutgoingRequest("POST", f"{target.tasks_path}/{self.task_id}/stop", body, None),
            read=lambda data: read_wire_model(WireStopAccepted, data, "the answer to stop()"),
            task_id=self.task_id,
            patient=False,
        )
        return TaskStopAccepted(task_id=self.task_id, accepted_at=accepted.accepted_at)

    # The overloads of `ask()` say why each form of `result` has its own.
    @overload
    async def next(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: None = None,
        streaming: bool | None = None,
    ) -> "AgentResponse[T_co]": ...
    @overload
    async def next(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: ResultWord,
        streaming: bool | None = None,
    ) -> "AgentResponse": ...
    @overload
    async def next(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: Mapping[str, object],
        streaming: Literal[False] | None = None,
    ) -> "AgentResponse[JsonValue]": ...
    @overload
    async def next(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: TypeForm[T],
        streaming: Literal[False] | None = None,
    ) -> "AgentResponse[T]": ...
    async def next(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: object = None,
        streaming: bool | None = None,
    ) -> "AgentResponse[object]":
        """Hand over a new Task that continues this one from the work done so far, even after a failure.

        It takes the options of `ask()`, with a `task_id` of its own.

        After a Task that was refused before it started, such as with an empty wallet, send that request again under a
        new `task_id` instead. Wait for `result()` first when the new Task needs the end of this one. Unless you give
        others, it keeps the `result`, `streaming` and `routing` of this one, but never its `deadline` or `priority`.
        """
        return await hand_over(
            self._shared,
            self.task_id,
            objective,
            self._reader if result is None else result_reader(result),
            task_id=task_id,
            deadline=deadline,
            priority=priority,
            routing=routing,
            files=files,
            streaming=streaming,
        )

    def _read(self, end: TaskEnd) -> T_co:
        log_end(end, self.task_id)
        if isinstance(end, BridgeTaskCompletedResponse):
            return self._reader.read(end.result, self.task_id)
        if isinstance(end, BridgeTaskErrorResponse):
            raise task_failure(end, self.task_id)
        raise task_stop(end, self.task_id)


def _skip(_: TaskStep) -> None:
    """Nobody reads the text of this Task."""
