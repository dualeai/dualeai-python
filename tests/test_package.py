"""A program in a process of its own, as a customer runs it."""

import asyncio
import os
import subprocess
import sys
from textwrap import dedent

from tests.support.live_task import TASKS, LiveTask, until
from tests.support.platform import Platform, Received, Reply

PROGRAM = """
import asyncio
from dataclasses import dataclass
from datetime import timedelta
from importlib.metadata import version

import dualeai
import dualeai.testing

sdk = dualeai.create_sdk()


@dataclass
class Order:
    units: int


@sdk.tool(description="Count the units of a product.", timeout=timedelta(seconds=5))
def count_units(sku: str) -> int:
    return len(sku)


async def main():
    async with sdk:
        task = await sdk.ask("Order what is missing.", task_id="order-1042", result=Order)
        print(await task.result(), dualeai.__version__ == version("dualeai"))


asyncio.run(main())
"""


async def test_an_installed_package_delegates_a_task_and_answers_its_call(platform: Platform) -> None:
    task = LiveTask(platform)
    answers: list[object] = []

    def take(request: Received) -> Reply:
        assert isinstance(request.body, dict)
        answers.extend(request.body.get("tool_results", []))
        return Reply(202)

    platform.on("http-bridge", "POST", TASKS, take)
    platform.on("http-bridge", "POST", "/v1/hpke/agent/registration", lambda _: Reply(202))
    # Counted from here, before the program has started.
    task.call("count_units", {"sku": "chair"})
    command = [sys.executable, "-I", "-W", "error", "-c", dedent(PROGRAM)]
    env = {**os.environ, "DUALEAI_ENDPOINT": platform.endpoint, "DUALEAI_TOKEN": platform.token}
    running = asyncio.create_task(
        asyncio.to_thread(subprocess.run, command, env=env, capture_output=True, text=True, timeout=20, check=False)
    )
    await until(lambda: answers or running.done())
    task.complete(None, {"units": 5})
    ended = await running
    assert (ended.stdout, ended.stderr) == ("Order(units=5) True\n", "")
    assert answers == [{"type": "success", "tool_call_id": "call-1", "output": {"result": 5}}]
