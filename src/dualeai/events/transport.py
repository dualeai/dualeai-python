"""What goes to a service or to the file storage, as the rest of the SDK sees it.

The real one encrypts (`http_transport.py`), the one of `dualeai.testing` answers from memory.
"""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias

Service: TypeAlias = Literal["http-bridge", "libraries", "analytics"]
"""The services that take encrypted requests, each by its public path."""
Method: TypeAlias = Literal["GET", "POST", "PATCH", "DELETE"]


@dataclass(frozen=True)
class Target:
    """Where the requests of a client go: the Tenant of its credential, and the Agent that does its Tasks."""

    tenant_id: str
    agent_id: str

    @property
    def tasks_path(self) -> str:
        """Give the path of the Tasks of this Agent."""
        return f"/v1/hpke/tenants/{self.tenant_id}/agents/{self.agent_id}/tasks"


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
    """What came back inside the encryption: the answer of a service, or a refusal of the encryption."""

    @property
    def status(self) -> int:
        """Give the status inside the encryption."""
        ...

    @property
    def headers(self) -> Mapping[str, str]:
        """Give the headers inside the encryption. Their names are in lowercase."""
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
        self, service: Service, request: Callable[[Target], OutgoingRequest]
    ) -> AbstractAsyncContextManager[Answer]:
        """Give what came back inside the encryption, whatever its status. Renews a refused credential once itself.

        A failure while the answer is read, inside the block, becomes the same errors as one before it.
        """
        ...

    async def prepare(self, service: Service) -> None:
        """Open the way to a service while something else is waited for.

        It raises nothing: the next request says what fails.
        """
        ...

    async def put(self, url: str, size: int, pieces: AsyncIterator[bytes]) -> StorageAnswer:
        """Send one part of a file to the address that Duale AI signed. No error quotes that address."""
        ...

    async def close(self) -> None:
        """Close every connection."""
        ...
