# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.6.0"]
# ///
"""Calls the Tool of `tools.py` by hand, as the model does: for a person, then for somebody else. Needs no token."""

import asyncio

from tools import declare_tools

from dualeai import TaskParticipant
from dualeai.testing import create_mock_sdk

sdk = create_mock_sdk()
declare_tools(sdk)


async def main() -> None:
    for person in ("user:ana", "user:ben"):
        print(person, await sdk.call_tool("read_order", {"order_id": "1042"}, started_by=TaskParticipant(id=person)))


asyncio.run(main())
