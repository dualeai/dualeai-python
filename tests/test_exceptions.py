"""The errors: what they say, what they hold, and which of them a program can try again."""

import copy
import pickle
from collections.abc import AsyncIterator
from dataclasses import replace

import pytest

from dualeai import DualeAISDK
from dualeai.exceptions import (
    BusinessError,
    ConfigurationError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAIError,
    ErrorFacts,
    LibraryUploadError,
    ResultValidationError,
    TaskFailedError,
    TaskStoppedError,
)
from dualeai.types import ErrorCode, LibraryDocumentReceipt, ProblemDetails, ProblemError, ResultIssue
from tests.support.libraries import ROOT
from tests.support.live_task import LiveTask
from tests.support.platform import Platform, Reply
from tests.support.shared import QUICK, sdk_on

TRACE = "0123456789abcdef0123456789abcdef"
DETAILS = ProblemDetails(
    status=409,
    title="Conflict",
    detail="Busy",
    error_code=ErrorCode.conflict,
    errors=(ProblemError(message="m", details="d", field=None),),
    retryable=True,
    retry_after_seconds=3,
    owner_action_required=None,
    error_category=None,
    trace_id=TRACE,
)
FACTS: ErrorFacts = {"code": "NEW", "retryable": True, "task_id": "t", "trace_id": TRACE, "problem_details": DETAILS}


@pytest.mark.parametrize(
    "error",
    [
        *(
            kind("What happened.", **FACTS)
            for kind in (DualeAIError, DualeAIAuthError, BusinessError, DualeAIConnectionError)
        ),
        ConfigurationError("What happened."),
        TaskFailedError("What happened.", **FACTS),
        TaskStoppedError("What happened.", cause="stop_request", reason="Enough.", **FACTS),
        ResultValidationError("What happened.", issues=[ResultIssue(path=("a", 0), message="m")], result={"a": [1]}),
        LibraryUploadError(
            "What happened.",
            filename="a.pdf",
            completed_receipts=[LibraryDocumentReceipt(document_id="d", library_id="l", filename="b.pdf")],
            **FACTS,
        ),
    ],
    ids=lambda error: type(error).__name__,
)
def test_an_error_crosses_a_process_whole(error: DualeAIError) -> None:
    error.add_note("said by the program")
    for other in (pickle.loads(pickle.dumps(error)), copy.copy(error), copy.deepcopy(error)):
        assert type(other) is type(error)
        assert (str(other), vars(other)) == (str(error), vars(error))


def problem(**more: object) -> dict[str, object]:
    return {"title": "Refused", "status": 422, "detail": "It is wrong", "error_code": "VALIDATION_ERROR", **more}


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    """A client that tries once: its first failure is the one that the program gets."""
    async with sdk_on(platform, replace(QUICK, attempts=1)) as one:
        yield one


async def refusal(platform: Platform, sdk: DualeAISDK, status: int, answer: object) -> DualeAIError:
    platform.on("libraries", "GET", ROOT, lambda _: Reply(status, answer))
    with pytest.raises(DualeAIError) as caught:
        await sdk.libraries.list()
    return caught.value


@pytest.mark.parametrize(
    ("status", "answer", "text"),
    [
        (404, problem(error_code="NOT_FOUND"), "Duale AI refused the request. It is wrong. (NOT_FOUND)"),
        (
            422,
            problem(trace_id=TRACE, errors=[{"message": "Too long.", "details": "d", "field": "body.objective"}]),
            "Duale AI refused the request. It is wrong. body.objective: Too long. "
            f"(VALIDATION_ERROR, trace ID {TRACE})",
        ),
        (
            400,
            problem(errors=[{"message": "It is wrong.", "details": "Two.", "field": None, "ai_hints": "Send one."}]),
            "Duale AI refused the request. It is wrong. Two. Send one. (VALIDATION_ERROR)",
        ),
        (
            503,
            problem(error_code="LATER_WORD", retry_after_seconds=7),
            "Duale AI could not answer. It is wrong. Try again in 7 s. (LATER_WORD)",
        ),
        (
            413,
            None,
            "Duale AI refused the request. It is too large (HTTP 413). "
            'Send large content as "files", and return less from a Tool.',
        ),
        (415, None, "Duale AI refused the request. HTTP 415."),
        (429, None, "Duale AI received too many requests at once. HTTP 429."),
    ],
)
async def test_a_refusal_says_each_thing_once(
    platform: Platform, sdk: DualeAISDK, status: int, answer: dict[str, object] | None, text: str
) -> None:
    error = await refusal(platform, sdk, status, answer)
    assert str(error) == text
    assert error.code == (answer["error_code"] if answer else "RATE_LIMIT_EXCEEDED" if status == 429 else None)


@pytest.mark.parametrize(
    ("status", "said", "kind", "retryable"),
    [
        (401, None, DualeAIAuthError, False),
        (403, None, DualeAIAuthError, False),
        (404, None, BusinessError, False),
        (409, True, BusinessError, True),
        (422, None, BusinessError, False),
        # It passes with time, even when the answer says that it does not.
        (429, False, DualeAIConnectionError, True),
        (500, None, DualeAIConnectionError, True),
        (500, False, DualeAIConnectionError, False),
        (503, None, DualeAIConnectionError, True),
    ],
)
async def test_what_can_be_tried_again(
    platform: Platform, sdk: DualeAISDK, status: int, said: bool | None, kind: type[DualeAIError], *, retryable: bool
) -> None:
    error = await refusal(platform, sdk, status, problem(retryable=said))
    assert (type(error), error.retryable) == (kind, retryable)


async def test_a_refusal_keeps_the_public_facts_of_the_answer(platform: Platform, sdk: DualeAISDK) -> None:
    more = {"errors": [{"message": "m", "details": "d", "field": None}], "retryable": False, "trace_id": TRACE}
    error = await refusal(platform, sdk, 422, problem(**more, added_later=1))
    assert (error.code, error.trace_id) == (ErrorCode.validation_error, TRACE)
    assert error.problem_details == ProblemDetails(
        status=422,
        title="Refused",
        detail="It is wrong",
        error_code=ErrorCode.validation_error,
        errors=(ProblemError(message="m", details="d", field=None),),
        retryable=False,
        retry_after_seconds=None,
        owner_action_required=None,
        error_category=None,
        trace_id=TRACE,
    )


async def test_a_task_that_failed_says_how_to_try_again(platform: Platform, sdk: DualeAISDK) -> None:
    data = problem(error_code="LLM_NO_PROGRESS", detail="No answer", retryable=True, trace_id=TRACE)
    LiveTask(platform, "order-1042").send({"type": "task.error", "data": data})
    with pytest.raises(TaskFailedError) as failed:
        await sdk.open_task("order-1042").result()
    assert str(failed.value) == (
        f"The Task order-1042 failed. No answer. A new try needs a new task_id. (LLM_NO_PROGRESS, trace ID {TRACE})"
    )
    assert failed.value.retryable
