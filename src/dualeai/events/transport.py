"""What leaves the program for a service or for the file storage, as the rest of the SDK sees it.

The real one encrypts (`http_transport.py`), the one of `dualeai.testing` answers from memory.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, Protocol, TypeAlias

Service: TypeAlias = Literal["http-bridge", "libraries"]
"""The services that take encrypted requests, each by its public path."""
TASKS: Final = "/v1/hpke/tasks"
"""The path of the Tasks. The same for every Agent: the credential says which one asks."""
Method: TypeAlias = Literal["GET", "POST", "PATCH", "DELETE"]


@dataclass(frozen=True)
class Caller:
    """Who the credential speaks for."""

    tenant_id: str
    agent_id: str


@dataclass(frozen=True)
class OutgoingRequest:
    """One request to a service."""

    method: Method
    path: str
    """With its query, for example `/v1/hpke/tenants/acme/library-1042/documents?limit=10`."""
    body: bytes | None
    """JSON."""
    last_event_id: str | None


class Answer(Protocol):
    """What a service answered."""

    @property
    def status(self) -> int:
        """Give the status of the service itself, inside the encryption."""
        ...

    async def read(self) -> bytes:
        """Give the whole body."""
        ...

    def iter_sse(self) -> AsyncIterator[bytes]:
        """Give each block of server-sent events, whole."""
        ...


@dataclass(frozen=True)
class StorageAnswer:
    """What the file storage answered to one part of a file."""

    status: int
    etag: str | None
    body: bytes


class Transport(Protocol):
    """The way out to the services and to the file storage.

    What fails raises a `DualeAIError`, never the error of a library underneath.
    """

    def send(
        self, service: Service, request: Callable[[Caller], OutgoingRequest]
    ) -> AbstractAsyncContextManager[Answer]:
        """Give the answer of the service, whatever its status. Renews a refused credential once by itself.

        A failure while the answer is read, inside the block, becomes the same errors as one before it.
        """
        ...

    async def put(self, url: str, size: int, pieces: AsyncIterator[bytes]) -> StorageAnswer:
        """Send one part of a file to the address that Duale AI signed. No error quotes that address."""
        ...

    def now(self) -> datetime:
        """Give the time at Duale AI, which sets the time limit of each Tool call."""
        ...

    async def close(self) -> None:
        """Close every connection."""
        ...
