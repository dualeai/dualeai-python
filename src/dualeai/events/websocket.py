"""The connection of an SDK Tool Host: the WebSocket that carries its messages, and why it does not open."""

import asyncio
from collections.abc import AsyncGenerator, Iterator
from contextlib import AsyncExitStack, suppress
from datetime import timedelta
from typing import Final

import aiohttp

from dualeai._failures import lost
from dualeai._platform_token import Credentials
from dualeai._wire import largest
from dualeai.config import TrustedRoots
from dualeai.events.http_transport import HttpTransport, Socket
from dualeai.events.transport import Target
from dualeai.models.bridge import ToolHostPieceBytes

PIECE_BYTES: Final = largest(ToolHostPieceBytes)
"""The largest message that travels whole, as text. A longer one travels as binary pieces of exactly this size, and a
shorter one, even empty, ends it. Something else can leave between two of them, such as a heartbeat."""
_LAST_WORDS: Final = timedelta(seconds=1)
"""For what still waits when a connection ends."""


class HostConnector:
    """Opens the connections of one service token. It belongs to the event loop that makes it."""

    def __init__(self, endpoint: str, credentials: Credentials, roots: TrustedRoots) -> None:
        self._endpoint = endpoint
        # The Agents are in the messages.
        self._way = HttpTransport(endpoint, credentials, None, roots, names_file=False)
        self._passed = 0
        """How many times in a row an ordinary request passed just after nobody answered a WebSocket."""

    @property
    def is_unsure(self) -> bool:
        """Say that the last failure proves nothing yet: one WebSocket can get lost by chance. The next try tells."""
        return self._passed == 1

    async def open(self, patience: timedelta, *, for_the_socket: timedelta) -> "HostConnection":
        """Open one connection. The WebSocket has its own limit, any other step `patience`. Raises why it failed."""
        # Zero again, unless this try ends in the same way.
        passed, self._passed = self._passed, 0
        async with AsyncExitStack() as way:
            opened = await way.enter_async_context(
                self._way.socket("http-bridge", _path, patience=patience, within=for_the_socket)
            )
            if opened is not None:
                socket, target = opened
                # Without an Agent, it is the service account.
                return HostConnection(socket, target.agent_id, way.pop_all())
        self._passed = passed + 1
        if self.is_unsure:
            raise lost("Duale AI did not accept the connection.")
        raise lost(
            f"SDK Tools need a WebSocket connection to {self._endpoint}, and something on the way refuses it or never "
            "answers. Ordinary requests pass. Ask whoever runs the proxy or the firewall to let WebSocket connections "
            "pass to this address, or to leave it out of TLS inspection."
        )

    async def close(self) -> None:
        """Close what the openings share."""
        await self._way.close()


def _path(target: Target) -> str:
    """Give the path of the hosts, inside the encryption."""
    return f"/v1/hpke/tenants/{target.tenant_id}/tool-hosts"


class HostConnection:
    """One open connection. What is said on it leaves in order."""

    def __init__(self, socket: Socket, service_account_id: str, way: AsyncExitStack[bool | None]) -> None:
        self.service_account_id = service_account_id
        self._socket = socket
        self._way = way
        """What to leave at the end, such as the key that this connection uses."""
        # Whoever says something never waits, and the WebSocket can ask to.
        self._out: asyncio.Queue[str | bytes | None] = asyncio.Queue()
        self._writer = asyncio.create_task(self._write(), name="dualeai: writing to Duale AI")

    def say(self, message: bytes) -> None:
        """Send one whole message, JSON. The pieces of a long one leave together."""
        for part in parts_of(message):
            self.say_part(part)

    def say_part(self, part: str | bytes) -> None:
        """Send a short message, or one piece of a long one."""
        self._out.put_nowait(part)

    async def _write(self) -> None:
        # The reading sees the same loss, and says so.
        with suppress(aiohttp.ClientError):
            while (part := await self._out.get()) is not None:
                await (self._socket.send_str(part) if isinstance(part, str) else self._socket.send_bytes(part))

    async def heard(self) -> AsyncGenerator[str | bytes | None, None]:
        """Give each whole message, and `None` for a piece of a long one that goes on, until the connection ends."""
        pieces = bytearray()
        async for message in self._socket:
            if message.type is aiohttp.WSMsgType.TEXT:
                yield message.data
                continue
            pieces += message.data
            if len(message.data) == PIECE_BYTES:
                yield None
                continue
            whole, pieces = bytes(pieces), bytearray()
            yield whole

    @property
    def close_code(self) -> int | None:
        """Why the connection ended, by the codes of the WebSocket protocol."""
        return self._socket.close_code

    async def close(self) -> None:
        """Send what still waits, then say goodbye. This also ends `heard()`."""
        self._out.put_nowait(None)
        await asyncio.wait({self._writer}, timeout=_LAST_WORDS.total_seconds())
        self._writer.cancel()
        await self._way.aclose()


def parts_of(message: bytes) -> Iterator[str | bytes]:
    """Give a message as it travels: whole, as text, or in pieces."""
    if len(message) <= PIECE_BYTES:
        yield message.decode()
        return
    # A length that is a multiple ends with an empty one.
    for at in range(0, len(message) + 1, PIECE_BYTES):
        yield message[at : at + PIECE_BYTES]
