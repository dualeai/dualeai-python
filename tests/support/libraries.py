"""The Libraries of the platform: they cut each file in parts, put it together again, then read it."""

import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qs, urlsplit

from dualeai.models.library import LibraryCreateRequest, LibraryDocumentCreateRequest, LibraryDocumentUploadRequest
from tests.support.platform import TENANT, Platform, Received, Reply

ROOT: Final = f"/v1/hpke/tenants/{TENANT}"
LIBRARY: Final = "0193b1f0-0000-7000-8000-000000000001"
UPLOADS: Final = f"{ROOT}/document-uploads"
DOCUMENTS: Final = f"{ROOT}/{LIBRARY}/documents"
SIGNATURE: Final = "X-Amz-Signature=0f%2F0f%2B0f"
"""What every address of the storage holds. Whoever has it can write the file."""
AT: Final = "2026-12-27T20:00:00.123456Z"


@dataclass
class Document:
    """A document as Duale AI holds it."""

    document_id: str
    filename: str
    description: str | None
    tags: dict[str, object]
    content: bytes
    status: str = "queued"
    failure: dict[str, object] | None = None

    def listed(self) -> dict[str, object]:
        """Give it as a list of documents does."""
        return {
            "document_id": self.document_id,
            "library_id": LIBRARY,
            "filename": self.filename,
            "description": self.description,
            "content_type": None,
            "size_bytes": len(self.content),
            "page_count": None,
            "created_at": AT,
            "deleted_at": None,
            "status": self.status,
            "progress_pct": None,
            "failure": self.failure,
            "tags": self.tags,
        }


def seen_twice(document: Document) -> None:
    """Read a document between two looks at it: it is ready at the third."""
    if document.status != "failed":
        document.status = "processing" if document.status == "queued" else "ready"


class Libraries:
    """Answers each request about files. A test can put another answer before one of these."""

    def __init__(self, platform: Platform) -> None:
        self.documents: list[Document] = []
        self.paths: list[str] = []
        """Of each Library that was asked for."""
        self.look: Callable[[Document], None] = seen_twice
        """What happens to a document each time that somebody lists it."""
        self.part_bytes = 1000
        self.storage = f"{platform.endpoint}/storage"
        self._platform = platform
        self._sizes: dict[str, int] = {}
        platform.on("libraries", "POST", ROOT, self.create)
        platform.on("libraries", "POST", UPLOADS, self.open_upload)
        platform.on("libraries", "POST", DOCUMENTS, self.add)
        platform.on("libraries", "GET", DOCUMENTS, self.list)

    @property
    def uploads(self) -> int:
        """How many files were announced."""
        return len(self._platform.bodies(UPLOADS))

    @property
    def parts(self) -> int:
        """How many parts were sent."""
        return sum(one.method == "PUT" for one in self._platform.outer)

    def content_of(self, document_id: str) -> bytes:
        """Give the bytes of a document."""
        return next(one.content for one in self.documents if one.document_id == document_id)

    def create(self, request: Received) -> Reply:
        """Create a Library."""
        path = LibraryCreateRequest.model_validate(request.body).path
        self.paths.append(path)
        times = {"updated_at": AT, "created_at": AT, "deleted_at": None}
        return Reply(
            201, {"id": LIBRARY, "path": path, "tags": {}, "updated_by": "service_account:stock-desk", **times}
        )

    def open_upload(self, request: Received) -> Reply:
        """Say where each part of a file goes."""
        size = LibraryDocumentUploadRequest.model_validate(request.body).size_bytes
        upload_id = str(uuid.uuid4())
        self._sizes[upload_id] = size
        parts = [
            {
                "part_number": number,
                "upload_url": f"{self.storage}/{upload_id}/{number}?{SIGNATURE}",
                "offset": offset,
                "length": min(self.part_bytes, size - offset),
            }
            for number, offset in enumerate(range(0, size, self.part_bytes), start=1)
        ]
        return Reply(201, {"upload_id": upload_id, "parts": parts, "expires_at": AT, "parts_expires_at": AT})

    def add(self, request: Received) -> Reply:
        """Put a file together. As Duale AI, refuse parts that are not in order, and another file than the one named."""
        asked = LibraryDocumentCreateRequest.model_validate(request.body)
        stored = {one.path: one.body for one in self._platform.outer if one.method == "PUT"}
        content = b""
        for number, part in enumerate(asked.parts, start=1):
            piece = stored[f"/storage/{asked.upload_id}/{number}?{SIGNATURE}"]
            assert (part.part_number, part.etag) == (number, etag_of(piece))
            content += piece
        assert len(content) == asked.size_bytes == self._sizes[str(asked.upload_id)]
        assert hashlib.sha256(content).hexdigest() == asked.content_sha256
        tags: dict[str, object] = {**(asked.tags or {})}
        document = Document(str(uuid.uuid4()), asked.filename, asked.description, tags, content)
        self.documents.append(document)
        receipt = {"document_id": document.document_id, "library_id": LIBRARY, "status": "queued"}
        return Reply(202, {**receipt, "location": f"documents/{document.document_id}"})

    def list(self, request: Received) -> Reply:
        """Give one document on each page, so that a reader of the first page alone is wrong."""
        [cursor] = parse_qs(urlsplit(request.path).query).get("cursor", ["&+0"])
        assert cursor.startswith("&+"), "the cursor came back changed"
        index = int(cursor.removeprefix("&+"))
        page = self.documents[index : index + 1]
        for document in page:
            self.look(document)
        following = f"&+{index + 1}" if index + 1 < len(self.documents) else None
        return Reply(200, {"documents": [one.listed() for one in page], "next_cursor": following})

    def refuse(self, filename: str, code: str, detail: str, *, retryable: bool) -> None:
        """Fail to read the documents that have this name, and read the others."""
        ids = {"request_id": None, "trace_id": "0af7651916cd43dd8448eb211c80319c"}
        problem = {"title": "Not read", "status": 422, "detail": detail, "error_code": code, "retryable": retryable}

        def look(document: Document) -> None:
            fails = document.filename == filename
            document.status = "failed" if fails else "ready"
            document.failure = {**problem, **ids} if fails else None

        self.look = look


def etag_of(data: bytes) -> str:
    """Name what the storage holds, as it does itself."""
    return f'"{hashlib.md5(data).hexdigest()}"'
