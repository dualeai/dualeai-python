"""The Libraries that the service account can access."""

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Final, TypeVar
from urllib.parse import urlencode

from pydantic import BaseModel

from dualeai._wire import checked_request, read_wire_model
from dualeai.attachments import library_call, poll, upload_files
from dualeai.context import Contexts
from dualeai.events.client import nothing
from dualeai.events.transport import Method
from dualeai.models.library import (
    LibraryCreateRequest,
    LibraryDocumentListRequest,
    LibraryListResponse,
    LibraryPatchRequest,
    LibraryResponseDocumentStatus,
    LibraryWithRevision,
    PublicIndexedDocument,
)
from dualeai.models.library import LibraryDocumentPage as WireDocumentPage
from dualeai.types import (
    FileInput,
    Library,
    LibraryDocument,
    LibraryDocumentFailure,
    LibraryDocumentPage,
    LibraryDocumentReceipt,
    Tags,
)

T = TypeVar("T")

_ID: Final = re.compile(r"[\w-]{10,128}", re.ASCII)
_ENDED: Final = (LibraryResponseDocumentStatus.ready, LibraryResponseDocumentStatus.failed)


class LibrariesClient:
    """The Libraries, collections of documents that your Agents can read."""

    def __init__(self, contexts: Contexts) -> None:
        self._contexts = contexts

    async def create(self, path: str) -> Library:
        """Create the Library, or give back the one that has this path.

        `path` is the whole path, such as `agent/purchasing/contracts` for the Agent `purchasing`. The service account
        supplied with this Agent can use only paths under `agent/purchasing/`: any other raises a `DualeAIAuthError`.
        """
        body = checked_request(LibraryCreateRequest, {"path": path}, {})
        return await self._call("POST", [], body, _read_library)

    async def list(self) -> tuple[Library, ...]:
        """Give every Library that the service account can access."""
        return await self._call("GET", [], None, _read_libraries)

    async def get(self, library_id: str) -> Library:
        """Give one Library."""
        path = [_checked_id(library_id)]
        return await self._call("GET", path, None, _read_library)

    async def update(self, library_id: str, *, path: str | None = None, tags: Tags | None = None) -> Library:
        """Change a Library. What you leave out stays, and `tags` replaces all the tags.

        A new `path` changes who can access the Library.
        """
        change: dict[str, object] = {}
        if path is not None:
            change["path"] = path
        if tags is not None:
            # The model takes a `dict` alone, and refuses what is no mapping.
            change["tags"] = dict(tags) if isinstance(tags, Mapping) else tags
        if not change:
            raise TypeError('libraries.update() needs a "path" or "tags" to change.')
        body = checked_request(LibraryPatchRequest, change, {})
        place = [_checked_id(library_id)]
        return await self._call("PATCH", place, body, _read_library)

    async def delete(self, library_id: str) -> None:
        """Delete a whole Library. Only a person can: with a service token, this raises a `DualeAIAuthError`."""
        path = [_checked_id(library_id)]
        await self._call("DELETE", path, None, nothing)

    async def upload(self, library_id: str, files: Sequence[FileInput]) -> tuple[LibraryDocumentReceipt, ...]:
        """Send the files and give a receipt for each, in the same order.

        A file sent again becomes a second document. `wait_for_document()` says when one is readable.
        """
        return await upload_files(await self._contexts.current(task_id=None), _checked_id(library_id), files)

    async def list_documents(
        self, library_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> LibraryDocumentPage:
        """Give some documents of a Library.

        Args:
            library_id: The `id` of the Library.
            limit: From 1 to 500. Default: 100.
            cursor: The `next_cursor` of the page before.
        """
        own = _checked_id(library_id)
        given = {name: value for name, value in (("limit", limit), ("cursor", cursor)) if value is not None}
        # The model needs every field: what is left out keeps the default of Duale AI.
        checked_request(LibraryDocumentListRequest, {"library_id": own, "limit": 100, "cursor": None, **given}, {})
        path = [own, f"documents?{urlencode(given)}" if given else "documents"]
        return await self._call("GET", path, None, _read_documents)

    async def get_document(self, library_id: str, document_id: str) -> LibraryDocument:
        """Give one document."""
        path = [_checked_id(library_id), "documents", _checked_id(document_id)]
        return await self._call("GET", path, None, _read_document)

    async def wait_for_document(self, library_id: str, document_id: str) -> LibraryDocument:
        """Wait until the document is `"ready"` or `"failed"`: read `status`.

        Only `asyncio.timeout()` around it limits the wait.
        """

        async def ended() -> LibraryDocument | None:
            document = await self.get_document(library_id, document_id)
            return document if document.status in _ENDED else None

        return await poll(await self._contexts.current(task_id=None), ended)

    async def delete_document(self, library_id: str, document_id: str) -> None:
        """Delete one document, which the Dashboard can restore for 30 days.

        Needs the permission `library:delete`, which the service account supplied with an Agent does not have.
        """
        path = [_checked_id(library_id), "documents", _checked_id(document_id)]
        await self._call("DELETE", path, None, nothing)

    async def _call(self, method: Method, path: Sequence[str], body: BaseModel | None, read: Callable[[bytes], T]) -> T:
        context = await self._contexts.current(task_id=None)
        return await library_call(context, method, path, body, read=read, task_id=None)


def _checked_id(value: object) -> str:
    """Refuse what is not one step of an address: another text, such as "..", would name something else there."""
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    kind = ValueError if isinstance(value, str) else TypeError
    raise kind("This is not the ID of a Library or of a document, as create(), list() and upload() give them.")


def _read_library(data: bytes) -> Library:
    return _library_of(read_wire_model(LibraryWithRevision, data, "a Library"))


def _read_libraries(data: bytes) -> tuple[Library, ...]:
    return tuple(map(_library_of, read_wire_model(LibraryListResponse, data, "the Libraries").libraries))


def _read_document(data: bytes) -> LibraryDocument:
    return _document_of(read_wire_model(PublicIndexedDocument, data, "a document"))


def _read_documents(data: bytes) -> LibraryDocumentPage:
    page = read_wire_model(WireDocumentPage, data, "the documents of a Library")
    return LibraryDocumentPage(documents=tuple(map(_document_of, page.documents)), next_cursor=page.next_cursor)


def _library_of(library: LibraryWithRevision) -> Library:
    return Library(
        id=str(library.id),
        path=library.path,
        tags=library.tags,
        updated_by=library.updated_by,
        updated_at=library.updated_at,
        created_at=library.created_at,
    )


def _document_of(document: PublicIndexedDocument) -> LibraryDocument:
    failure = document.failure
    return LibraryDocument(
        document_id=str(document.document_id),
        library_id=str(document.library_id),
        filename=document.filename,
        description=document.description,
        content_type=document.content_type,
        size_bytes=document.size_bytes,
        page_count=document.page_count,
        # A plain text, so that nothing of the generated models shows.
        status=str(document.status),
        progress_pct=document.progress_pct,
        failure=None
        if failure is None
        else LibraryDocumentFailure(
            code=str(failure.error_code),
            title=failure.title,
            detail=failure.detail,
            retryable=failure.retryable,
            trace_id=failure.trace_id,
        ),
        tags=document.tags,
        created_at=document.created_at,
    )
