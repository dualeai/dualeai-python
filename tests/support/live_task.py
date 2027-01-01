"""A Task that runs on the platform of a test: a reader gets every event, or those after the last one that it read."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Self

from tests.support.platform import CUT, TENANT, Answer, Cut, Platform, Received
from tests.support.shared import OPENING, event

TASKS = f"/v1/hpke/tenants/{TENANT}/agents/stock-desk/tasks"
"""Those of the Agent `stock-desk`."""
LLM_COSTS = f"/v1/hpke/metrics/tenant/{TENANT}/task-llm-costs"
"""The LLM costs of the Tasks that the request names."""
_ENDS = ("task.completed", "task.error", "task.stopped")


def status_path(task_id: str) -> str:
    """The path of the status of a Task of this Agent."""
    return f"/v1/hpke/agents/stock-desk/tasks/{task_id}/status"


class LiveTask:
    """What the Agent does, as a test writes it."""

    def __init__(self, platform: Platform, task_id: str = "order-1042") -> None:
        self.id = task_id
        self.readers = 0
        """How many connections read it now."""
        self.instead: list[Answer] = []
        """The next readings get these answers, once each, in place of the events."""
        self._hosts = platform.tool_calls
        self._blocks: list[tuple[str, str]] = []
        self._sequence = 0
        self._losses = 0
        self._news = asyncio.Event()
        platform.on("http-bridge", "GET", f"{TASKS}/{task_id}", self._answer)

    def send(self, data: dict[str, object]) -> Self:
        """Add an event."""
        whole: dict[str, object] = {"timestamp": datetime.now(UTC).isoformat(), **data}
        if str(data["type"]).startswith("content."):
            del whole["timestamp"]
        self._blocks.append((str(data["type"]), event(len(self._blocks) + 1, whole)))
        self._wake()
        if data["type"] in _ENDS:
            self._hosts.end_task(self.id)
        return self

    def write(self, text: str) -> Self:
        """Add a piece of the text."""
        self._sequence += 1
        return self.send({"type": "content.delta", "delta": text, "generation": 1, "sequence": self._sequence})

    def complete(self, completion: str | None = "done", validated_data: object = None) -> Self:
        """End the Task well."""
        return self.send(
            {"type": "task.completed", "result": {"completion": completion, "validated_data": validated_data}}
        )

    def lose(self) -> None:
        """Break every connection that reads it."""
        self._losses += 1
        self._wake()

    def _wake(self) -> None:
        news, self._news = self._news, asyncio.Event()
        news.set()

    def _answer(self, request: Received) -> Answer:
        if self.instead:
            return self.instead.pop(0)
        return self._events(int(request.headers.get("last-event-id", "0").partition(":")[0]))

    async def _events(self, position: int) -> AsyncIterator[str | Cut]:
        losses = self._losses
        self.readers += 1
        try:
            yield OPENING
            while True:
                news = self._news
                if self._losses != losses:
                    yield CUT
                    return
                if position == len(self._blocks):
                    await news.wait()
                    continue
                kind, block = self._blocks[position]
                position += 1
                yield block
                if kind in _ENDS:
                    return
        finally:
            self.readers -= 1


async def until(true: Callable[[], object]) -> None:
    """Wait until something is true."""
    async with asyncio.timeout(10):
        while not true():  # noqa: ASYNC110 -- a test waits for anything that it can see, which sets no event
            await asyncio.sleep(0.001)


async def settled(work: Awaitable[object]) -> BaseException | None:
    """Give the error of a call, or `None`."""
    try:
        await work
    except BaseException as error:  # noqa: BLE001 -- whatever it is, the test asserts it
        return error
    return None
