# /// script
# requires-python = ">=3.11"
# dependencies = ["dualeai~=0.6.0"]
# ///
"""Keeps the text and the status of an answer apart, as a screen shows them.

Needs DUALEAI_TOKEN and DUALEAI_AGENT_ID.
"""

import asyncio
from dataclasses import dataclass
from typing import Literal

from dualeai import DualeAIError, TaskStoppedError, create_sdk


@dataclass
class View:
    text: str = ""
    status: Literal["waiting", "writing", "complete", "stopped", "failed"] = "waiting"


def show(view: View) -> None:
    """Stands for your own screen."""
    print(f"[{view.status}] {view.text}")


sdk = create_sdk()


async def main() -> None:
    view = View()
    show(view)
    try:
        task = await sdk.ask("Tell a short story about a person and a robot who work together.", streaming=True)
        async for text in task.stream_text():
            # The whole text replaces the earlier one: never add the two.
            view.text, view.status = text, "writing"
            show(view)
        # The loop ended without an error, so the last text is the final one.
        view.status = "complete"
    except TaskStoppedError:
        view.status = "stopped"
    except DualeAIError:
        view.status = "failed"
    show(view)


asyncio.run(main())
