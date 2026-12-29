"""The errors that Duale AI, the network or a Task cause.

A sentence that only one module needs stands in that module.
"""

import copy
import os
import re
import socket
import ssl
from datetime import timedelta
from errno import errorcode
from http import HTTPStatus

from dualeai._wire import read_wire_model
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

SEND_LESS = 'Send large content as "files", and return less from a Tool.'
"""What to do about a request that is too large."""

_CHECK_THE_WAY = 'Check the network, "endpoint", and any proxy or firewall on the way.'


# A refusal


def problem_of(data: bytes) -> WireProblem | None:
    """Read what Duale AI says of a refusal. `None` when it says nothing, or something that the model refuses."""
    try:
        return read_wire_model(WireProblem, data, "a refusal")
    except DualeAIConnectionError:
        # The status says enough to choose the error.
        return None


def answer_error(status: int, problem: WireProblem | None) -> DualeAIError:
    """Give the error of an answer that is not a success."""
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
        return DualeAIAuthError, "Duale AI refused the token or a permission."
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


def unreachable(word: str) -> DualeAIConnectionError:
    """Give the error of a request that did not reach Duale AI. `word` names the cause, such as `system_word()`."""
    return lost(f"Duale AI could not be reached ({word}). {_CHECK_THE_WAY}")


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
    while link is not None:
        deepest = link
        if isinstance(link, ssl.SSLCertVerificationError):
            # The one of aiohttp has no word of its own: its cause, the next link, has it.
            word = getattr(link, "verify_message", None)
        elif isinstance(link, socket.gaierror):
            word = link.strerror
        elif isinstance(link, OSError) and link.errno is not None and link.errno in errorcode:
            word = os.strerror(link.errno)
        link = link.__cause__
    return word or type(deepest).__name__


def silent(delay: timedelta) -> DualeAIConnectionError:
    """Give the error of a request that nobody answered in time."""
    return lost(f"Duale AI did not answer within {delay.total_seconds():g} s.")


def outer_failure(status: int, retry_after: str | None) -> DualeAIConnectionError:
    """Say what an HTTP answer outside the encryption means: from the edge of Duale AI, or from something on the way.

    `retry_after` is the header of that name.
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


def clock_error(gap: timedelta | None) -> DualeAIConnectionError:
    """Name a wrong clock. `gap` says how far Duale AI is ahead, when it says it."""
    how_far = ""
    if gap is not None:
        how_far = f", {round(abs(gap).total_seconds())} s {'ahead' if gap < timedelta(0) else 'behind'}"
    return DualeAIConnectionError(
        f"The clock of this machine is wrong{how_far}: Duale AI refuses its encrypted requests. Set it, then try again."
    )


def can_be_running(task_id: str) -> str:
    """Tell how to never start a second Task."""
    return (
        f'The Task can be running: to never start a second one, send the same request again with task_id="{task_id}".'
    )


def closed_error(task_id: str | None) -> DualeAIConnectionError:
    """Give the error of a call that `close()` ended, or that came after it."""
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
