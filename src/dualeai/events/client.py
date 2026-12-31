"""One call with its retries, and one reading of a Task."""

import logging
import random
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, timedelta
from http import HTTPStatus
from typing import Final, TypeAlias, get_args

from typing_extensions import TypeVar

from dualeai._failures import answer_error, connection_lost, for_caller, problem_of, refused_inside
from dualeai._wire import read_wire_model
from dualeai.context import Context, Limit
from dualeai.events.transport import Answer, OutgoingRequest, Service, Target
from dualeai.exceptions import DualeAIError
from dualeai.models.bridge import (
    BridgeContentDeltaResponse,
    BridgeContentResetResponse,
    BridgeTaskCompletedResponse,
    BridgeTaskErrorResponse,
    BridgeTaskStoppedResponse,
    BridgeToolUseResponse,
)
from dualeai.types import ErrorCode

log = logging.getLogger("dualeai")
T = TypeVar("T")

TaskEnd: TypeAlias = BridgeTaskCompletedResponse | BridgeTaskErrorResponse | BridgeTaskStoppedResponse
"""The event that ends a Task."""
TaskStep: TypeAlias = BridgeContentDeltaResponse | BridgeContentResetResponse | BridgeToolUseResponse
"""Any other event."""
_EVENTS: Final[dict[str, type[TaskEnd | TaskStep]]] = {
    get_args(event.model_fields["type"].annotation)[0]: event for event in get_args(TaskEnd | TaskStep)
}
"""The events that this version knows, by name."""

_LONGEST_WAIT: Final = timedelta(seconds=60)
"""A longer wait asked by Duale AI becomes an error that says how long. A `patient` caller waits it."""

CHECK_THE_AGENT: Final = (
    "Check the Agent: DUALEAI_AGENT_ID or create_sdk(agent_id=…) names it, by the ID on its page in the Platform. "
    "Without this setting, the SDK uses the ID of the token's service account."
)
"""A service token does not say which Agent works, and a wrong Agent is refused in the words of a missing permission."""

Progress: TypeAlias = Callable[[], None]
"""Something works: the failures before it no longer count."""


def nothing(_: bytes) -> None:
    """Read an answer that has no body."""


async def call(
    context: Context,
    service: Service,
    request: Callable[[Target], OutgoingRequest],
    *,
    read: Callable[[bytes], T],
    task_id: str | None,
    patient: bool,
) -> T:
    """Send one request, again when the failure can pass: each does one thing, even when it arrives twice."""

    async def once(limit: Limit, _: Progress) -> T:
        limit.within(context.timing.call)
        async with context.transport.send(service, request) as answer:
            # The files of a Task go to the folder of its Agent.
            await _refuse_failure(answer, names_agent=service == "http-bridge" or task_id is not None)
            return read(await answer.read())

    return await attempt(context, once, task_id=task_id, patient=patient)


async def _refuse_failure(answer: Answer, *, names_agent: bool) -> None:
    """Raise the error of an answer that is not a success. `names_agent` says that the request depends on the Agent."""
    if HTTPStatus.OK <= answer.status < HTTPStatus.MULTIPLE_CHOICES:
        return
    data = await answer.read()
    refused = refused_inside(answer.status, answer.headers, data)
    if refused is not None:
        raise refused
    error = answer_error(answer.status, problem_of(data))
    if names_agent and answer.status == HTTPStatus.FORBIDDEN:
        error.args = (f"{error} {CHECK_THE_AGENT}",)
    raise error


async def attempt(
    context: Context, work: Callable[[Limit, Progress], Awaitable[T]], *, task_id: str | None, patient: bool
) -> T:
    """Try `work` until it succeeds, fails too often in a row, or fails in a way that no try repairs.

    `task_id` is put on the error. A `patient` caller tries for as long as the failure can pass.
    """
    timing = context.timing
    failures = 0

    def progress() -> None:
        nonlocal failures
        failures = 0

    while True:
        try:
            async with context.wait() as limit:
                return await work(limit, progress)
        except DualeAIError as caught:
            error = caught
        failures += 1
        asked = _asked_wait(error, timing.crowded_wait)
        if not error.retryable or (not patient and (failures >= timing.attempts or asked > _LONGEST_WAIT)):
            raise for_caller(error, task_id)

        # A patient caller can fail for days: without this bound, the power passes what a `timedelta` holds.
        usual = min(timing.first_wait * 2 ** min(failures - 1, 10), timing.last_wait)
        # The random part spreads the calls that failed together.
        delay = max(asked, usual) + timing.first_wait * random.random()
        # A long outage is worth one warning.
        level = logging.WARNING if failures == timing.attempts else logging.INFO
        # Its text alone: the traceback of the error can hold the signed address of a file.
        log.log(level, "%s The SDK tries again.", str(error), extra={"task_id": task_id, "trace_id": error.trace_id})
        # After `close()`, the next try says so.
        with suppress(DualeAIError):
            await context.pause(delay)


def _asked_wait(error: DualeAIError, crowded: timedelta) -> timedelta:
    """Say how long Duale AI asks to wait."""
    details = error.problem_details
    if details is not None and details.retry_after_seconds is not None:
        return timedelta(seconds=details.retry_after_seconds)
    return crowded if error.code == ErrorCode.rate_limit_exceeded else timedelta(0)


def log_end(end: TaskEnd, task_id: str) -> None:
    """Say when a Task ended: whoever changed a request but kept its ID learns that the answer is an old one."""
    log.info(
        "Task %s ended on %s UTC.",
        task_id,
        f"{end.timestamp.astimezone(UTC):%Y-%m-%d at %H:%M}",
        extra={"task_id": task_id},
    )


async def follow_task(context: Context, task_id: str, on_step: Callable[[TaskStep], None], *, patient: bool) -> TaskEnd:
    """Read a Task from its first event, and give the one that ended it.

    When the connection is lost, another one goes on after the last event that came. `on_step` gets every event that
    this version knows, but the last one, in order.
    """
    silence = context.timing.silence
    last_event_id: str | None = None

    def request(target: Target) -> OutgoingRequest:
        return OutgoingRequest("GET", f"{target.tasks_path}/{task_id}", None, last_event_id)

    async def once(limit: Limit, progress: Progress) -> TaskEnd:
        nonlocal last_event_id
        limit.within(silence)
        async with context.transport.send("http-bridge", request) as answer:
            await _refuse_failure(answer, names_agent=True)
            async for data in answer.iter_sse():
                limit.within(silence)
                # The encryption gives whole blocks, whose lines end with LF.
                lines = (line.partition(":") for line in data.decode(errors="replace").split("\n"))
                fields = {name: value.strip() for name, _, value in lines}
                # This one opens the stream. Any other, an event or a sign of life, says that the connection works.
                if "retry" not in fields:
                    progress()
                last_event_id = fields.get("id") or last_event_id
                name = fields.get("event", "")
                if name not in _EVENTS:
                    # A sign of life, or an event of a later version.
                    continue
                event = read_wire_model(_EVENTS[name], fields.get("data", ""), name)
                if isinstance(event, TaskEnd):
                    return event
                on_step(event)
        raise connection_lost(None)

    return await attempt(context, once, task_id=task_id, patient=patient)
