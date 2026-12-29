"""An SDK on the platform of the tests, with short waits, and the events of a Task."""

import json
from dataclasses import replace
from datetime import timedelta

from dualeai.context import TIMING, Timing
from dualeai.sdk import DualeAISDK, connected_sdk
from tests.support.platform import Platform

_SOON = timedelta(milliseconds=1)
QUICK = replace(TIMING, first_wait=_SOON, last_wait=10 * _SOON, crowded_wait=_SOON)
"""The real waits, except the one before a new try."""


def sdk_on(platform: Platform, timing: Timing = QUICK) -> DualeAISDK:
    """A client with a token of the service account supplied with the Agent `stock-desk`.

    Only a limit that the test expects to reach is short. One that it must not reach leaves room for a slow computer: no
    test here checks a speed.
    """
    return connected_sdk(
        token=platform.token, agent_id=..., endpoint=platform.endpoint, trusted_roots_file=..., timing=timing
    )


def event(number: int, data: dict[str, object]) -> str:
    """One event of a Task, as Duale AI writes it."""
    return f"id: {number}:1\nevent: {data['type']}\ndata: {json.dumps(data)}\n\n"


def completed(number: int, completion: str | None = "done", validated_data: object = None) -> str:
    """The event of a Task that ends well."""
    result = {"completion": completion, "validated_data": validated_data}
    return event(number, {"type": "task.completed", "timestamp": "2026-12-28T00:00:00Z", "result": result})


def delta(number: int, *, sequence: int) -> str:
    """One piece of the text."""
    return event(number, {"type": "content.delta", "delta": "a", "generation": 1, "sequence": sequence})


OPENING = "retry: 3000\n\n"
"""The block that opens a stream of Duale AI."""
SIGN_OF_LIFE = ": keep-alive\n\n"
