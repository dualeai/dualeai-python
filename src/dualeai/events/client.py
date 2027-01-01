"""One call with its retries, and one reading of a Task."""

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from datetime import UTC, timedelta
from http import HTTPStatus
from typing import Final, TypeAlias, get_args

from typing_extensions import TypeVar

from dualeai._failures import CHECK_THE_AGENT, connection_lost, for_caller, refusal_error
from dualeai._log import log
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
)
from dualeai.types import ErrorCode

T = TypeVar("T")

TaskEnd: TypeAlias = BridgeTaskCompletedResponse | BridgeTaskErrorResponse | BridgeTaskStoppedResponse
"""The event that ends a Task."""
TaskStep: TypeAlias = BridgeContentDeltaResponse | BridgeContentResetResponse
"""Any other event."""
_EVENTS: Final[dict[str, type[TaskEnd | TaskStep]]] = {
    get_args(event.model_fields["type"].annotation)[0]: event for event in get_args(TaskEnd | TaskStep)
}
"""The events that this version knows, by name."""

_LONGEST_WAIT: Final = timedelta(seconds=60)
"""A longer wait asked by Duale AI becomes an error that says how long."""

_END_OF_STREAM: Final = timedelta(milliseconds=100)
"""The result of a Task is here, and waits no longer than this for the end of its stream."""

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
) -> T:
    """Send one request, again when the failure can pass: each does one thing, even when it arrives twice."""

    async def once(limit: Limit, _: Progress) -> T:
        limit.within(context.timing.call)
        async with context.transport.send(service, request) as answer:
            # The files of a Task go to the folder of its Agent.
            await _refuse_failure(answer, names_agent=service == "http-bridge" or task_id is not None)
            return read(await answer.read())

    return await attempt(context, once, task_id=task_id)


async def _refuse_failure(answer: Answer, *, names_agent: bool) -> None:
    """Raise the error of an answer that is not a success. `names_agent` says that the request depends on the Agent."""
    if HTTPStatus.OK <= answer.status < HTTPStatus.MULTIPLE_CHOICES:
        return
    data = await answer.read()
    error = refusal_error(answer.status, answer.headers, data)
    if names_agent and answer.status == HTTPStatus.FORBIDDEN:
        error.args = (f"{error} {CHECK_THE_AGENT}",)
    raise error


async def attempt(context: Context, work: Callable[[Limit, Progress], Awaitable[T]], *, task_id: str | None) -> T:
    """Try `work` until it succeeds, fails too often in a row, or fails in a way that no try repairs.

    `task_id` is put on the error.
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
        if not error.retryable or failures >= timing.attempts or asked > _LONGEST_WAIT:
            raise for_caller(error, task_id)

        usual = min(timing.first_wait * 2 ** (failures - 1), timing.last_wait)
        # The random part spreads the calls that failed together.
        delay = max(asked, usual) + timing.first_wait * random.random()
        # Its text alone: the traceback of the error can hold the signed address of a file.
        log.info("%s The SDK tries again.", str(error), extra={"task_id": task_id, "trace_id": error.trace_id})
        try:
            await context.pause(delay)
        except DualeAIError as ended:
            # By `close()`, or by a signal that ends the process.
            raise for_caller(ended, task_id) from None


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


async def _read_out(events: AsyncIterator[bytes], limit: Limit) -> None:
    """Read the end of a stream, which comes just after its last event: the next request then uses its connection."""
    try:
        with suppress(Exception):
            async with asyncio.timeout(_END_OF_STREAM.total_seconds()):
                async for _ in events:
                    pass
    except asyncio.CancelledError:
        # `close()` and a signal end the wait for a result, not one that is here.
        if not limit.is_given_up:
            raise


async def follow_task(context: Context, task_id: str, on_step: Callable[[TaskStep], None]) -> TaskEnd:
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
            events = answer.iter_sse()
            async for data in events:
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
                    await _read_out(events, limit)
                    return event
                on_step(event)
        raise connection_lost(None)

    return await attempt(context, once, task_id=task_id)
