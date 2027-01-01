"""What a function can ask of the SDK about the call that it answers."""

import time
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True, kw_only=True)
class TaskParticipant:
    """Who wrote to a Task, as Duale AI verified it. The model never writes it."""

    id: str
    """`user:…` for a person, `service_account:…` for a service account. It never changes."""


class ToolContext:
    """The call that a function answers. Add a parameter `ctx: ToolContext` to get it: the model never sees nor sets it.

    A test calls the function with one of its own.
    """

    def __init__(
        self,
        *,
        task_id: str,
        tool_call_id: str,
        timeout: timedelta,
        started_by: TaskParticipant,
        corrected_by: tuple[TaskParticipant, ...] = (),
    ) -> None:
        self.task_id = task_id
        """The Task that calls."""
        self.tool_call_id = tool_call_id
        """Names the call. It is the same in every run of the call, but the model can ask again under a new one: when
        the function changes something, give the change its own key, such as `refund-1042`, and make it only once. For
        something new, such as an order, build the key from `task_id` and what is ordered, never from this ID alone."""
        self.started_by = started_by
        """Who started the Task. The function decides what they may read or change. For a website, it is its service
        account: save the visitor under `task_id` before `ask()`."""
        self.corrected_by = corrected_by
        """Who else wrote to the Task before this call, each one once. Empty when nobody did."""
        self._ends_at = time.monotonic() + timeout.total_seconds()

    def remaining_seconds(self) -> float:
        """Say how long somebody still waits for the answer: until the time limit of the call, or the end of the host.

        After it, or when the Task ends or another host gets the call before, an `async def` function is cancelled. When
        Duale AI refuses the token or a permission, the function has 8 seconds left. A plain `def` goes on, but nobody
        waits for it any more, and it keeps its place among the calls that run at once.
        """
        return max(0.0, self._ends_at - time.monotonic())

    def __repr__(self) -> str:
        return f"ToolContext(task_id={self.task_id!r}, tool_call_id={self.tool_call_id!r})"


def end_within(context: ToolContext, delay: timedelta) -> None:
    """Bring the end of a call forward: nobody waits for it after `delay`."""
    context._ends_at = min(context._ends_at, time.monotonic() + delay.total_seconds())  # noqa: SLF001 -- a public setter would be offered to every function
