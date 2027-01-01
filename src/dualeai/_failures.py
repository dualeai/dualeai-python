"""The errors that Duale AI, the network or a Task cause.

A sentence that only one module needs stands in that module.
"""

import asyncio
import copy
import os
import re
import socket
import ssl
from collections.abc import Mapping
from datetime import timedelta
from errno import errorcode
from http import HTTPStatus

import aiohttp

from dualeai._wire import clock_gap, read_wire_model
from dualeai.exceptions import (
    BusinessError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAIError,
    TaskFailedError,
    TaskStoppedError,
)
from dualeai.models.bridge import BridgeTaskErrorResponse, BridgeTaskStoppedResponse
from dualeai.models.problem_details import ProblemDetails as WireProblem
from dualeai.types import ErrorCode, ProblemDetails, ProblemError

REFUSED = "Duale AI refused the token or a permission."
"""A refused request, and a refused Task in the answer to a list, read alike."""
SEND_LESS = 'Send large content as "files", and return less from a Tool.'
"""What to do about a request that is too large."""

CHECK_THE_AGENT = (
    "Check the Agent: DUALEAI_AGENT_ID or create_sdk(agent_id=…) names it, by the ID on its page in the Platform. "
    "Without this setting, the SDK uses the ID of the token's service account."
)
"""A service token does not say which Agent works, and a wrong Agent is refused in the words of a missing permission."""

_WRONG_DATE = b'"https://iana.org/assignments/http-problem-types#date"'
"""The `type` of the refusal of a request whose time is too far from the clock of Duale AI (RFC 9458, section 6.5.2).

With its quotes, it is never found inside a longer text: JSON writes a quote there as `\\"`."""

_FURTHEST_AHEAD = timedelta(seconds=30)
_FURTHEST_BEHIND = timedelta(seconds=330)
"""Between them, Duale AI accepts the clock of this machine: "Check the time" in `PROTOCOL.md` of hpke-http."""


# A refusal


def problem_of(data: bytes) -> WireProblem | None:
    """Read what Duale AI says of a refusal. `None` when it says nothing, or something that the model refuses."""
    try:
        return read_wire_model(WireProblem, data, "a refusal")
    except DualeAIConnectionError:
        # The status says enough to choose the error.
        return None


def refusal_error(status: int, headers: Mapping[str, str], data: bytes) -> DualeAIError:
    """Give the error of an answer inside the encryption that is not a success."""
    return _refused_unread(status, headers, data) or answer_error(status, problem_of(data))


def _refused_unread(status: int, headers: Mapping[str, str], data: bytes) -> DualeAIError | None:
    """Give the error of a request that the encryption opened, then refused. `None` for any other answer.

    A service gives a `content-type` with each 400, 409 and 421. The encryption gives a status alone, except for a wrong
    date. Its 500 and 503 also give `None`: they mean the same as those of a service.
    """
    if _WRONG_DATE in data:
        return date_error(clock_gap(headers["date"]))
    if "content-type" in headers:
        return None
    if status == HTTPStatus.BAD_REQUEST:
        # Something on the way cut it: a request that is too large never leaves.
        return unopened()
    if status == HTTPStatus.CONFLICT:
        # It arrived twice, or Duale AI cannot tell that it came once. The next try is another request.
        return lost("Duale AI received a request twice.")
    if status == HTTPStatus.MISDIRECTED_REQUEST:
        # It arrived under the name of another host: "endpoint", or something on the way, is wrong.
        return outer_failure(status, None)
    return None


def answer_error(status: int, problem: WireProblem | None) -> DualeAIError:
    """Give the error of a refusal by a service, from what it says of it."""
    kind, sentence = _meaning(status)
    crowded = status == HTTPStatus.TOO_MANY_REQUESTS
    said = problem.retryable if problem else None
    if problem is not None:
        why = _explanation(problem, None)
    elif status == HTTPStatus.REQUEST_ENTITY_TOO_LARGE:
        why = f"It is too large (HTTP 413). {SEND_LESS}"
    else:
        why = f"HTTP {status}."
    return kind(
        f"{sentence} {why}",
        code=known_code(problem.error_code) if problem else ErrorCode.rate_limit_exceeded if crowded else None,
        # A 429 passes with time, even when the answer says that it does not. When Duale AI cannot tell, its contract
        # advises to give up: a 5xx is tried again all the same, since the Task ID makes two sendings one Task.
        retryable=crowded or (status >= HTTPStatus.INTERNAL_SERVER_ERROR if said is None else said),
        trace_id=problem.trace_id if problem else None,
        problem_details=public_details(problem) if problem else None,
    )


def _meaning(status: int) -> tuple[type[DualeAIError], str]:
    if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
        return DualeAIAuthError, REFUSED
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        # The request itself is right, so this is no BusinessError.
        return DualeAIConnectionError, "Duale AI received too many requests at once."
    if HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR:
        return BusinessError, "Duale AI refused the request."
    return DualeAIConnectionError, "Duale AI could not answer."


def known_code(code: str) -> ErrorCode | str:
    """Give the member of the list when this version knows the word."""
    try:
        return ErrorCode(code)
    except ValueError:
        return code


def _explanation(problem: WireProblem, advice: str | None) -> str:
    """Say what Duale AI says of a failure: each refused field with its reason, and when to come back."""
    sentences = [problem.detail]
    for error in problem.errors or ():
        if error.field is not None:
            sentences.append(f"{error.field}: {error.message}")
        else:
            sentences += [error.message, error.details, error.ai_hints or ""]
    if problem.retry_after_seconds is not None:
        sentences.append(f"Try again in {problem.retry_after_seconds} s")
    if advice is not None:
        sentences.append(advice)
    # `detail` often says again what an error says.
    once = dict.fromkeys(sentence.strip().rstrip(".") for sentence in sentences)
    text = " ".join(f"{sentence}." for sentence in once if sentence)
    facts = [problem.error_code] + ([f"trace ID {problem.trace_id}"] if problem.trace_id else [])
    return f"{text} ({', '.join(facts)})"


def public_details(problem: WireProblem) -> ProblemDetails:
    """Give the public form of a refusal."""
    return ProblemDetails(
        status=problem.status,
        title=problem.title,
        detail=problem.detail,
        error_code=known_code(problem.error_code),
        errors=tuple(
            ProblemError(message=error.message, details=error.details, field=error.field)
            for error in problem.errors or ()
        ),
        retryable=problem.retryable,
        retry_after_seconds=problem.retry_after_seconds,
        owner_action_required=problem.owner_action_required,
        error_category=problem.error_category,
        trace_id=problem.trace_id,
    )


# A loss


def lost(sentence: str) -> DualeAIConnectionError:
    """Give the error of a request that had no answer: sent again later, it can succeed."""
    return DualeAIConnectionError(sentence, retryable=True)


def unopened() -> DualeAIConnectionError:
    """Give the error of a request that Duale AI could not decrypt, or not to its end."""
    return lost("Duale AI could not open an encrypted request.")


def unreachable(endpoint: str, why: str) -> DualeAIConnectionError:
    """Give the error of a request that did not reach Duale AI. `why` is a few words, such as those of the system."""
    return lost(
        f"Duale AI cannot be reached at {endpoint}: {why}. Check this address, the network, and any proxy or firewall "
        "on the way."
    )


def foreign_answer() -> DualeAIConnectionError:
    """Give the error of an answer that is not in the form of Duale AI, such as the page of a hotel network."""
    return lost('The answer did not come from Duale AI. Check "endpoint", and any proxy or firewall on the way.')


def connection_lost(error: BaseException | None) -> DualeAIConnectionError:
    """Give the error of an answer that stopped before its end."""
    return lost(f"The connection to Duale AI was lost{'' if error is None else f' ({system_word(error)})'}.")


def system_word(error: BaseException) -> str:
    """Name the deepest cause in the words of the system. The text of an error is left out: it can quote an address."""
    word = None
    deepest = error
    link: BaseException | None = error
    # Python ends a wait at its time limit with a cancellation, which says less than the limit.
    while link is not None and not isinstance(link, asyncio.CancelledError):
        deepest = link
        if isinstance(link, ssl.SSLError):
            # Its number is none of the system's. The one that aiohttp puts around it has neither word: its cause, the
            # next link, has them.
            word = getattr(link, "verify_message", None) or getattr(link, "reason", None)
        elif isinstance(link, socket.gaierror):
            word = link.strerror
        elif isinstance(link, OSError) and link.errno is not None and link.errno in errorcode:
            word = os.strerror(link.errno)
        elif isinstance(link, aiohttp.ServerDisconnectedError):
            word = "the connection was closed"
        link = link.__cause__
    return word or type(deepest).__name__


def silent(delay: timedelta) -> DualeAIConnectionError:
    """Give the error of a request that nobody answered in time."""
    return lost(f"Duale AI did not answer within {delay.total_seconds():g} s.")


def outer_failure(status: int, retry_after: str | None) -> DualeAIConnectionError:
    """Give the error of a refusal that comes without a word of Duale AI, from its HTTP status.

    `retry_after` is the header of that name, or `None` when nobody can read it.
    """
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        sentence = "Duale AI received too many requests at once from this address."
        # Something on the way can write anything there. A number of seconds is read, never a date, which a wrong clock
        # would misread. Ten digits are more than any wait.
        seconds = int(retry_after) if retry_after is not None and re.fullmatch("[0-9]{1,9}", retry_after) else None
        details = None
        if seconds is not None:
            details = ProblemDetails(
                status=status,
                title="Too Many Requests",
                detail=sentence,
                error_code=ErrorCode.rate_limit_exceeded,
                errors=(),
                retryable=True,
                retry_after_seconds=seconds,
                owner_action_required=None,
                error_category=None,
                trace_id=None,
            )
            sentence += f" Try again in {seconds} s."
        return DualeAIConnectionError(
            sentence, code=ErrorCode.rate_limit_exceeded, retryable=True, problem_details=details
        )
    if status == HTTPStatus.REQUEST_TIMEOUT or status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        return lost(f"Duale AI could not answer (HTTP {status}).")
    return DualeAIConnectionError(
        f"The request was refused before Duale AI could read it (HTTP {status}). "
        'Check "endpoint", and any proxy or firewall on the way.'
    )


class ClockError(DualeAIConnectionError):
    """The clock of this machine is wrong. It has a type for the SDK alone: whoever calls it catches the parent."""


def date_error(gap: timedelta) -> DualeAIConnectionError:
    """Give the error of a request whose date Duale AI refuses. `gap` says how far Duale AI is ahead now."""
    if -_FURTHEST_AHEAD < gap < _FURTHEST_BEHIND:
        # Duale AI accepts this clock: the machine slept after it wrote the request, or something on the way kept it.
        # The next try has a new date.
        return lost("An encrypted request arrived too late at Duale AI.")
    side = "ahead" if gap < timedelta(0) else "behind"
    return ClockError(
        f"The clock of this machine is wrong, {round(abs(gap).total_seconds())} s {side}: Duale AI refuses its "
        "encrypted requests. Set it, then try again."
    )


def can_be_running(task_id: str) -> str:
    """Tell how to never start a second Task."""
    return (
        f'The Task can be running: to never start a second one, send the same request again with task_id="{task_id}".'
    )


def closed_error(task_id: str | None) -> DualeAIConnectionError:
    """Give the error of a call that `close()` or a signal ended, or that came after `close()`."""
    return DualeAIConnectionError("The SDK was closed before this call ended. close() stops no Task.", task_id=task_id)


# The end of a Task


def task_failure(event: BridgeTaskErrorResponse, task_id: str) -> TaskFailedError:
    """Give the error of a Task that failed."""
    problem = event.data
    retryable = problem.retryable is True
    why = _explanation(problem, "A new try needs a new task_id" if retryable else None)
    return TaskFailedError(
        f"The Task {task_id} failed. {why}",
        code=known_code(problem.error_code),
        retryable=retryable,
        task_id=task_id,
        trace_id=problem.trace_id,
        problem_details=public_details(problem),
    )


def task_stop(event: BridgeTaskStoppedResponse, task_id: str) -> TaskStoppedError:
    """Give the error of a Task that was stopped."""
    return TaskStoppedError(
        f"The Task {task_id} was stopped. {event.reason}", cause=event.cause, reason=event.reason, task_id=task_id
    )


# One error, several callers


def for_caller(error: DualeAIError, task_id: str | None) -> DualeAIError:
    """Give the error that one caller gets.

    A copy, because one failure can end several calls, and each needs its own Task and its own traceback.
    """
    own = copy.copy(error)
    own.task_id = task_id
    return own
