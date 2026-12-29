# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.5.0"]
# ///
"""Sends a file with a Task: uv run examples/document_upload.py path/to/file.pdf.

Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from dualeai import LibraryUploadError, RoutingPolicy, create_sdk

sdk = create_sdk()


async def main(path: Path) -> None:
    try:
        # Returns once Duale AI can read the file and has accepted the Task. This can take minutes.
        task = await sdk.ask(
            "Summarize the attached document and list its main sections.",
            files=[(path, f"Document: {path.name}")],
            routing=RoutingPolicy(target_accuracy=0.3, cost_sensitivity=1),
        )
    except LibraryUploadError as error:
        # No Task started. The text names the file, and holds the trace ID that lets the support of Duale AI find the
        # failure.
        sys.exit(str(error))
    print(await task.result())


parser = argparse.ArgumentParser(description="Send a file with a Task.")
parser.add_argument("path", type=Path)
asyncio.run(main(parser.parse_args().path))
