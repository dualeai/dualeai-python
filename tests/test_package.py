"""The SDK in a process of its own, as a customer runs it."""

import asyncio
import os
import subprocess
import sys
from textwrap import dedent

from tests.support.live_task import TASKS, LiveTask, until
from tests.support.platform import Platform, Reply
from tests.support.tool_calls import Run

SCRIPT = """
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
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))

    async def act() -> Run:
        run = await platform.tool_calls.offer("count_units", {"sku": "chair"}, task_id=task.id)
        await until(lambda: run.results)
        task.complete(None, {"units": 5})
        return run

    agent = asyncio.create_task(act())
    command = [sys.executable, "-I", "-W", "error", "-c", dedent(SCRIPT)]
    env = {**os.environ, "DUALEAI_ENDPOINT": platform.endpoint, "DUALEAI_TOKEN": platform.token}
    ended = await asyncio.to_thread(
        subprocess.run, command, env=env, capture_output=True, text=True, timeout=20, check=False
    )
    assert (ended.stdout, ended.stderr) == ("Order(units=5) True\n", "")
    assert (await agent).results == [{"type": "success", "output": {"result": 5}}]
