"""A Task for a web page, which reads it with `EventSource`."""

import json
import logging
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType
from typing import Final

from dualeai.context import Contexts
from dualeai.events.client import TaskEnd
from dualeai.events.text import text_steps
from dualeai.exceptions import DualeAIError, ResultValidationError, TaskFailedError, TaskStoppedError
from dualeai.result_schema import ResultReader

log = logging.getLogger("dualeai")

_RETURN: Final = timedelta(seconds=3)
"""When the answer ends without `done`, the browser asks again after this wait."""
_SIGN_OF_LIFE: Final = b":\n\n"
"""A comment, which `EventSource` skips."""
_HEADERS: Final = MappingProxyType(
    {
        "Content-Type": "text/event-stream",
        # The text belongs to one person, so no cache keeps it. A proxy or a middleware that compresses holds
        # messages back.
        "Cache-Control": "no-store, no-transform",
        # The same for the proxies that follow nginx.
        "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
    }
)


@dataclass(frozen=True, kw_only=True)
class TaskPage:
    """The answer to a page, for a web framework that sends an async body.

    With FastAPI: `StreamingResponse(page.body, page.status, page.headers)`.
    """

    status: int
    headers: Mapping[str, str]
    body: AsyncGenerator[bytes, None]
    """It reads the Task while the page reads it. Closing it ends the reading, never the Task."""


def task_page(
    contexts: Contexts, task_id: str, reader: ResultReader[object], read: Callable[[TaskEnd], object]
) -> TaskPage:
    """Answer at once: the Task is read when the page reads the body. `read` gives the result, or raises."""
    return TaskPage(status=200, headers=_HEADERS, body=_blocks(contexts, task_id, reader, read))


async def _blocks(
    contexts: Contexts, task_id: str, reader: ResultReader[object], read: Callable[[TaskEnd], object]
) -> AsyncGenerator[bytes, None]:
    """Give what the page receives. Never says more than the text, the checked result and the status.

    The rest goes to the log. After a failure that can pass, it ends without `done`, so that the browser asks again.
    """
    yield f"retry: {_RETURN // timedelta(milliseconds=1)}\n\n".encode()
    status = "failed"
    sent = b""
    try:
        context = await contexts.current(task_id=task_id)
        # Twelve signs of life in one `silence`: most proxies cut an answer that is silent for 60 seconds.
        async with aclosing(text_steps(context, task_id, quiet=context.timing.silence / 12)) as steps:
            async for step in steps:
                if step is None:
                    yield _SIGN_OF_LIFE
                elif not isinstance(step, str):
                    result = reader.to_json(read(step))
                    if result != sent:
                        yield b"data: " + result + b"\n\n"
                    status = "completed"
                elif reader.is_text:
                    sent = reader.to_json(step)
                    yield b"data: " + sent + b"\n\n"
                    await context.pause(context.timing.step)
    except TaskStoppedError:
        status = "stopped"
    except (TaskFailedError, ResultValidationError) as error:
        log.warning("%s", error, extra=_facts(task_id, error))
    except DualeAIError as error:
        if contexts.refused:
            return
        if error.retryable:
            log.warning(
                "to_sse() lost Duale AI: the page asks again by itself. %s", error, extra=_facts(task_id, error)
            )
            return
        log.error("to_sse() could not follow the Task to its end. %s", error, extra=_facts(task_id, error))
    yield f"event: done\ndata: {json.dumps({'status': status})}\n\n".encode()


def _facts(task_id: str, error: DualeAIError) -> dict[str, str | None]:
    """For the log."""
    return {"task_id": task_id, "trace_id": error.trace_id}
