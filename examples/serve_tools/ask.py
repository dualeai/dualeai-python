# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.6.0"]
# ///
"""Delegates a Task that needs the Tool of `host.py`, and declares none. Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID."""

import asyncio

from dualeai import create_sdk


async def main() -> None:
    async with create_sdk() as sdk:
        task = await sdk.ask("What is the state of order 1042?")
        print(await task.result())


asyncio.run(main())
