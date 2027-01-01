"""An SDK on the platform of the tests, with short waits, and the events of a Task."""

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import EllipsisType

from dualeai.context import TIMING, Timing
from dualeai.sdk import DualeAISDK, connected_sdk
from tests.support.platform import Platform

_SOON = timedelta(milliseconds=1)
_NEVER = timedelta(seconds=20)
QUICK_HOST = replace(
    TIMING.host,
    busy=50 * _SOON,
    idle=100 * _SOON,
    dead=_NEVER,
    dead_large=_NEVER,
    mute=_NEVER,
    open=_NEVER,
    open_late=_NEVER,
    accept=_NEVER,
    tries=tuple(wait * _SOON for wait in (1, 1, 2, 4, 7)),
    spread=_SOON,
    back_busy=(timedelta(0), _SOON),
    back_idle=(_SOON, 2 * _SOON),
    stop=_NEVER,
    linger=timedelta(0),
    receipts=_NEVER,
)
"""The waits of a host, without the seconds that spare a network."""
QUICK = replace(TIMING, first_wait=_SOON, last_wait=10 * _SOON, crowded_wait=_SOON, held=_NEVER, host=QUICK_HOST)
"""The real waits, except the ones before a new try, and those of a host."""


def sdk_on(
    platform: Platform,
    timing: Timing = QUICK,
    *,
    token: str | None = None,
    agent_id: str | EllipsisType = ...,
    trusted_roots_file: Path | EllipsisType = ...,
    max_concurrent_tools: int = 100,
) -> DualeAISDK:
    """A client with a token of the service account supplied with the Agent `stock-desk`.

    Only a limit that the test expects to reach is short. One that it must not reach leaves room for a slow computer: no
    test here checks a speed.
    """
    return connected_sdk(
        token=token or platform.token,
        agent_id=agent_id,
        endpoint=platform.endpoint,
        trusted_roots_file=trusted_roots_file,
        max_concurrent_tools=max_concurrent_tools,
        timing=timing,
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
