# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.5.0"]
# ///
"""Prints an answer while it is written. Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID."""

import asyncio

from dualeai import create_sdk

sdk = create_sdk()


async def main() -> None:
    task = await sdk.ask("Write a short poem.", streaming=True)

    printed = ""
    async for text in task.stream_text():
        # Each step gives the whole text so far. A terminal cannot take back what it printed, so a corrected text comes
        # again.
        print(text.removeprefix(printed) if text.startswith(printed) else f"\n[corrected]\n{text}", end="", flush=True)
        printed = text
    print()


asyncio.run(main())
