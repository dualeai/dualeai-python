"""The errors of the SDK. The text of each says what happened, and what to correct."""

from collections.abc import Sequence

from typing_extensions import TypedDict, Unpack

from dualeai.types import ErrorCode, LibraryDocumentReceipt, ProblemDetails, ResultIssue


class ErrorFacts(TypedDict, total=False):
    """What every error can hold beside its text."""

    code: ErrorCode | str | None
    retryable: bool
    task_id: str | None
    trace_id: str | None
    problem_details: ProblemDetails | None


class DualeAIError(Exception):
    """The base of every error of the SDK, except the `TypeError` and the `ValueError` of a wrong option."""

    # Each fact has a default, which says that it is not known: `copy` and `pickle` build an error from its text alone.
    def __init__(
        self,
        message: str,
        *,
        code: ErrorCode | str | None = None,
        retryable: bool = False,
        task_id: str | None = None,
        trace_id: str | None = None,
        problem_details: ProblemDetails | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        """Duale AI's word for the failure, such as `"BILLING_LIMIT_EXCEEDED"`. `None` when it gave none."""
        self.retryable = retryable
        """`True` when a later try can succeed. After a `TaskFailedError`, that try needs a new `task_id`."""
        self.task_id = task_id
        self.trace_id = trace_id
        """For the support of Duale AI: it finds this failure."""
        self.problem_details = problem_details


class DualeAIAuthError(DualeAIError):
    """The token or a permission is refused. A wrong `agent_id` shows as a missing permission."""


class BusinessError(DualeAIError):
    """Duale AI refused the request, such as a wrong value, or the ID of a Library that does not exist."""


class DualeAIConnectionError(DualeAIError):
    """No usable answer came, and the Task can still be running.

    When `retryable`, wait, then make the same call again, with the `task_id` of this error for `ask()` and `next()`:
    `problem_details.retry_after_seconds` says how long when Duale AI asks for a wait. Otherwise, correct what the text
    names, such as the clock of the machine.
    """


class ConfigurationError(DualeAIError):
    """A setting is missing or refused, such as the token, or the SDK cannot trust or read the key of the endpoint.

    Functions that cannot be served raise it too: `serve_tools()` finds none or runs already, or they are too large
    together.
    """


class TaskFailedError(DualeAIError):
    """The Task failed, and `code` says why.

    It never runs again: use a new `task_id`, or continue it with `next()`, unless it was refused before it started,
    such as with an empty wallet.
    """


class TaskStoppedError(DualeAIError):
    """The Task was stopped before its end. `next()` continues it: after `"wallet_empty"`, reload the wallet first."""

    def __init__(self, message: str, *, cause: str = "", reason: str = "", **facts: Unpack[ErrorFacts]) -> None:
        super().__init__(message, **facts)
        self.cause = cause
        """`"stop_request"`: somebody asked for it. `"wallet_empty"`: the money ran out."""
        self.reason = reason
        """The text given to `stop()`, or the words of Duale AI."""


class ResultValidationError(DualeAIError):
    """The result does not have the type that was asked for."""

    def __init__(
        self, message: str, *, issues: Sequence[ResultIssue] = (), result: object = None, **facts: Unpack[ErrorFacts]
    ) -> None:
        super().__init__(message, **facts)
        self.issues = tuple(issues)
        """Where the result differs, and how. The text of the error gives only places: the rest can quote it."""
        self.result = result
        """The result that was paid for. The text of the error leaves it out."""


class LibraryUploadError(DualeAIError):
    """A file could not be opened, sent or read. No Task started.

    When `retryable`, send the same `ask()` again, with the `task_id` of this error, or give `libraries.upload()` the
    files that `completed_receipts` lacks. Otherwise, correct what the text names.
    """

    def __init__(
        self,
        message: str,
        *,
        filename: str = "",
        completed_receipts: Sequence[LibraryDocumentReceipt] = (),
        **facts: Unpack[ErrorFacts],
    ) -> None:
        super().__init__(message, **facts)
        self.filename = filename
        self.completed_receipts = tuple(completed_receipts)
        """The files of the same call that arrived."""
