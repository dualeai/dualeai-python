"""What a function can ask of the SDK about the call that it answers."""

import time
from datetime import timedelta


class ToolContext:
    """The call that a function answers. Add a parameter `ctx: ToolContext` to get it: the model never sees nor sets it.

    A test calls the function with one of its own.
    """

    def __init__(self, *, task_id: str, tool_call_id: str, timeout: timedelta) -> None:
        self.task_id = task_id
        """The Task that calls. Save who asks under this ID before `ask()`: the model never chooses it."""
        self.tool_call_id = tool_call_id
        """Names the call. A call can come twice, and the model can ask again under a new ID: when the function changes
        something, give the change its own key, such as `refund-1042`, and make it only once."""
        self._ends_at = time.monotonic() + timeout.total_seconds()

    def remaining_seconds(self) -> float:
        """Say how long somebody still waits for the answer: until the time limit of the call, or the end of `close()`.

        After it, or when the Task ends before, an `async def` function is cancelled. A plain `def` goes on, but the
        Task no longer waits for it.
        """
        return max(0.0, self._ends_at - time.monotonic())

    def __repr__(self) -> str:
        return f"ToolContext(task_id={self.task_id!r}, tool_call_id={self.tool_call_id!r})"


def end_within(context: ToolContext, delay: timedelta) -> None:
    """Bring the end of a call forward: the program closes."""
    context._ends_at = min(context._ends_at, time.monotonic() + delay.total_seconds())  # noqa: SLF001 -- a public setter would be offered to every function
