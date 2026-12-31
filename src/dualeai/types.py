"""The public types, except the errors and what a Tool receives."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from os import PathLike
from typing import IO, Literal, TypeAlias

from pydantic import JsonValue
from typing_extensions import TypedDict

from dualeai.models.capability import Capability
from dualeai.models.priority_class import PriorityClass
from dualeai.models.public_error_code import PublicErrorCode as ErrorCode

__all__ = [
    "Capability",
    "ErrorCode",
    "FileData",
    "FileInput",
    "JsonValue",
    "Library",
    "LibraryDocument",
    "LibraryDocumentFailure",
    "LibraryDocumentPage",
    "LibraryDocumentReceipt",
    "PriorityClass",
    "ProblemDetails",
    "ProblemError",
    "ResultIssue",
    "ResultWord",
    "RoutingPolicy",
    "Tags",
    "TaskLLMCost",
    "TaskOutcome",
    "TaskStopAccepted",
]

ResultWord: TypeAlias = Literal["text", "json", "markdown", "html", "xml", "yaml", "csv"]
"""The form of a text answer. `"json"` gives a string: give a type to get an object."""


@dataclass(frozen=True, kw_only=True)
class ProblemError:
    """One refused value of a request."""

    message: str
    details: str
    field: str | None


@dataclass(frozen=True, kw_only=True)
class ProblemDetails:
    """The answer of Duale AI behind an error, as far as this version knows its fields."""

    status: int
    title: str
    detail: str
    error_code: ErrorCode | str
    errors: tuple[ProblemError, ...]
    retryable: bool | None
    """`None` when Duale AI cannot tell."""
    retry_after_seconds: int | None
    """How long to wait before you try again. `None` when Duale AI asks for no wait."""
    owner_action_required: bool | None
    """`True` when an administrator must first change the account or its settings."""
    error_category: str | None
    trace_id: str | None


@dataclass(frozen=True, kw_only=True)
class ResultIssue:
    """One place where a result differs from the type that was asked for."""

    path: tuple[str | int, ...]
    message: str


class RoutingPolicy(TypedDict, total=False):
    """What weighs in the choice of a model.

    The numbers go from 0 to 1. In `next()`, a preference that is left out keeps the one of the earlier Task, and `None`
    or an empty list clears it.
    """

    target_accuracy: float | None
    """Higher when a mistake costs more."""
    target_permissiveness: float | None
    """Higher for a model that answers sensitive but allowed requests directly, instead of holding back."""
    cost_sensitivity: float | None
    """Higher for a cheaper model. By default, lower prices weigh a little. With 0 or `None`, they do not."""
    speed_preference: float | None
    """Higher for a faster answer."""
    required_capabilities: Sequence[Capability | str]
    """What the work needs, such as `["legal"]`: `Capability` lists the words. When no model has them all, the closest
    one is used."""
    preferred_capabilities: Sequence[Capability | str]
    """What would help the work, without being needed."""


@dataclass(frozen=True)
class FileData:
    """A file that you hold in memory or have open.

    An open file is one that `open(…, "rb")` gives, or the file inside an upload, such as `upload.file` in FastAPI. The
    SDK reads it from its start and never closes it. Do not give it to two calls at the same time. The Agent reads
    `filename` and `description`.
    """

    data: bytes | IO[bytes]
    filename: str
    description: str | None = None


FileInput: TypeAlias = FileData | PathLike[str] | tuple[PathLike[str], str]
"""A path of this computer, a path with a description for the Agent, or data. Never a `str`: a name that a visitor typed
must not read your disk."""


@dataclass(frozen=True, kw_only=True)
class TaskOutcome:
    """The status of a Task, why it failed, and its times."""

    # `str` lets a later version of Duale AI add a word, and the words let an editor propose them.
    status: Literal["running", "completed", "stopped", "failed", "outcome_not_recorded"] | str  # noqa: PYI051
    """`"running"`, or how the Task ended: `"completed"`, `"stopped"` or `"failed"`, which never change once the Task
    has started. With `"outcome_not_recorded"`, the Task is over: call `result()`, with a time limit, to learn how it
    ended. A later version of Duale AI may add a word for a Task that is not over."""
    error_code: str | None
    """Why the Task is `"failed"`: a word of `ErrorCode`, or one that a later version of Duale AI adds. `None` for every
    other status, and when no reason is recorded."""
    started_at: datetime | None
    """`None` when the Task was refused before it started."""
    ended_at: datetime | None
    """When the Task ended or was refused. `None` with `"running"` and `"outcome_not_recorded"`."""


@dataclass(frozen=True, kw_only=True)
class TaskLLMCost:
    """An estimate of what your model providers charge for a Task."""

    by_currency: Mapping[str, Decimal]
    """One amount for each currency, such as `{"USD": Decimal("0.624213")}`. Amounts in different currencies are never
    added together. A model call adds nothing when it was made before its Model Route had the prices that it needs, or
    when its endpoint reports no token usage. So an empty mapping means that the cost is unknown, not zero."""


@dataclass(frozen=True, kw_only=True)
class TaskStopAccepted:
    """Duale AI received the request to stop.

    It says neither that the Task exists nor that it stopped: `result()` says how the Task ended.
    """

    task_id: str
    accepted_at: datetime


Tags: TypeAlias = Mapping[str, str | int | float | bool]


@dataclass(frozen=True, kw_only=True)
class Library:
    """A collection of documents that your Agents can read."""

    id: str
    path: str
    tags: Tags
    updated_by: str
    """`"user:"`, `"agent:"` or `"service_account:"`, then the ID."""
    updated_at: datetime
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class LibraryDocumentFailure:
    """Why Duale AI could not read a document."""

    code: str
    title: str
    detail: str
    retryable: bool
    """`True` when the same file, sent again, can succeed. This document stays `"failed"`."""
    trace_id: str | None


@dataclass(frozen=True, kw_only=True)
class LibraryDocument:
    """One document of a Library."""

    document_id: str
    library_id: str
    filename: str
    description: str | None
    content_type: str | None
    size_bytes: int
    page_count: int | None
    """`None` until the pages are counted, and for good when the document failed before."""
    # TODO: with `str` alone, an editor proposes no word. Type this as `TaskOutcome.status`, the words and `str`.
    status: str
    """`"queued"`, `"processing"`, `"ready"` or `"failed"`. A later version of Duale AI may add a word."""
    progress_pct: float | None
    """From 0 to 100. `None` while the document is `"queued"`."""
    failure: LibraryDocumentFailure | None
    """Why the document is `"failed"`. `None` for every other status."""
    tags: Tags
    created_at: datetime


@dataclass(frozen=True, kw_only=True)
class LibraryDocumentPage:
    """Some documents of a Library."""

    documents: tuple[LibraryDocument, ...]
    next_cursor: str | None
    """Give it to the next call. `None` on the last page."""


@dataclass(frozen=True, kw_only=True)
class LibraryDocumentReceipt:
    """A file that arrived."""

    document_id: str
    library_id: str
    filename: str
