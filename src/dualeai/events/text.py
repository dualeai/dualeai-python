"""The live text of a Task."""

import asyncio
import contextvars
from collections.abc import AsyncGenerator
from datetime import timedelta

from dualeai.context import Context
from dualeai.events.client import TaskEnd, TaskStep, follow_task
from dualeai.models.bridge import BridgeContentDeltaResponse


async def text_steps(
    context: Context, task_id: str, *, quiet: timedelta | None, apart: timedelta
) -> AsyncGenerator[str | TaskEnd | None, None]:
    """Give the whole text so far, each time it changes, then the event that ended the Task.

    The pieces that are already here make one step. Two texts come at least `apart`, and the end waits for nothing.
    `None` comes when nothing changed for as long as `quiet`.
    """
    generation = 0
    # By position, since they can cross.
    pieces: dict[int, str] = {}
    # Those that are not in `text` yet.
    fresh: dict[int, str] = {}
    last = -1
    text = ""
    changed = asyncio.Event()

    def on_step(step: TaskStep) -> None:
        nonlocal generation, pieces, fresh, last, text
        if step.generation < generation:
            return
        if step.generation > generation:
            # A new attempt replaces the text of the one before.
            generation, pieces, fresh, last, text = step.generation, {}, {}, -1, ""
        if isinstance(step, BridgeContentDeltaResponse):
            fresh[step.sequence] = step.delta
        changed.set()

    ending = context.start(
        follow_task(context, task_id, on_step),
        name=f"reading Task {task_id}",
        variables=contextvars.Context(),
    )
    ending.add_done_callback(lambda _: changed.set())
    shown = ""
    try:
        while True:
            try:
                async with asyncio.timeout(None if quiet is None else quiet.total_seconds()):
                    await changed.wait()
            except TimeoutError:
                yield None
                continue
            changed.clear()
            if ending.done():
                yield await context.join(ending, task_id=task_id)
                return
            if fresh:
                pieces |= fresh
                # Joining all of them each time would cost more and more in a long answer.
                text = text + _joined(fresh) if min(fresh) > last else _joined(pieces)
                last, fresh = max(last, *fresh), {}
            if text != shown:
                shown = text
                yield text
                if apart:
                    await asyncio.wait({ending}, timeout=apart.total_seconds())
    finally:
        ending.cancel()


def _joined(pieces: dict[int, str]) -> str:
    return "".join(pieces[one] for one in sorted(pieces))
