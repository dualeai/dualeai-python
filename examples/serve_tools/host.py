# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.6.0"]
# ///
"""Serves the Tool of `tools.py` to every Task of the Agent, until SIGTERM or Ctrl+C.

Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID.
"""

import asyncio

from tools import declare_tools

from dualeai import create_sdk

sdk = create_sdk(max_concurrent_tools=10)
declare_tools(sdk)


async def main() -> None:
    await sdk.serve_tools()
    # Close your own connections here, such as those to your database.


asyncio.run(main())
