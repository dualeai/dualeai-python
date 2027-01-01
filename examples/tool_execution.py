# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.6.0", "pydantic~=2.12"]
# ///
"""Declares one Tool, and delegates a Task that calls it. Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID."""

import asyncio
from datetime import timedelta
from typing import Annotated

from pydantic import Field

from dualeai import create_sdk

sdk = create_sdk()


@sdk.tool(description="Return the units available for one product.", timeout=timedelta(seconds=30))
def lookup_stock(sku: Annotated[str, Field(description="Product code, such as sku-widget")]) -> dict[str, str | int]:
    return {"sku": sku, "available": 12}


async def main() -> None:
    task = await sdk.ask("Use lookup_stock to report the units available for sku-widget.")
    print(await task.result())


asyncio.run(main())
