"""An Agent on the platform of a test: it does its work once for each Task that the program delegates."""

import asyncio
import re
from collections.abc import Mapping

from pydantic import JsonValue

from tests.support.live_task import TASKS, LiveTask
from tests.support.platform import Platform, Received, Reply, problem


class PlayedAgent:
    """Plays every Task as `play` says."""

    def __init__(self, platform: Platform) -> None:
        self.asked: dict[str, dict[str, JsonValue]] = {}
        """The request of each Task, by its ID."""
        self.tasks: dict[str, LiveTask] = {}
        self.stopped: list[str] = []
        self._platform = platform
        self._answers: dict[str, asyncio.Future[JsonValue]] = {}
        self._plays: list[asyncio.Task[None]] = []
        platform.on("http-bridge", "POST", TASKS, self._take)
        platform.on("http-bridge", "POST", "/v1/hpke/agent/registration", lambda _: Reply(202))
        platform.on("http-bridge", "POST", re.compile(r"/stop$"), self._stop)

    async def play(self, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        """Do one Task, from its request to its end."""
        raise NotImplementedError

    async def call(self, task: LiveTask, name: str, inputs: Mapping[str, object]) -> JsonValue:
        """Call a function of the program, and give what the model reads."""
        call_id = f"call-{len(self._answers)}"
        answer = self._answers[call_id] = asyncio.get_running_loop().create_future()
        # The time limit of the declaration ends the function first, however busy this computer is.
        task.call(name, inputs, call_id=call_id)
        return await answer

    def end(self) -> None:
        """Raise what `play` raised."""
        for play in self._plays:
            if not play.cancel():
                play.result()

    def _take(self, request: Received) -> Reply:
        body = request.body
        assert isinstance(body, dict)
        if body["type"] == "tool_results":
            for one in body["tool_results"]:
                self._answers[one["tool_call_id"]].set_result(one["output" if one["type"] == "success" else "message"])
        elif body["task_id"] not in self.asked:
            self.asked[body["task_id"]] = body
            task = self.tasks[body["task_id"]] = LiveTask(self._platform, body["task_id"])
            self._plays.append(asyncio.create_task(self._play(task, body)))
        return Reply(202)

    async def _play(self, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        try:
            await self.play(task, body)
        except BaseException:
            # The program must not wait for an Agent that is wrong.
            task.send({"type": "task.error", "data": problem(500, "INTERNAL_ERROR", "This Task failed.")})
            raise

    def _stop(self, request: Received) -> Reply:
        self.stopped.append(request.path.split("/")[-2])
        return Reply(202, {"task_id": self.stopped[-1], "accepted_at": "2026-12-28T00:00:00Z"})
