"""Hosts of functions in their own processes, and a bad line between them and the platform."""

import asyncio
import json
import math
import os
import signal
import sys
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, TypeAlias
from urllib.parse import urlsplit

from tests.support.platform import Platform

Work: TypeAlias = Literal[
    "ask",
    "ask, and read nothing",
    "serve",
    "serve two Agents",
    "serve with a log that exits",
    "serve with a log that sends mails",
    "serve without a name server",
    "fork often",
    "fork behind the log",
    "close, then fork behind the log",
    "fork behind the log of five customers",
]
_SCRIPT = Path(__file__).parents[1] / "processes" / "host.py"
_FORKED = "ignore:This process :DeprecationWarning"
"""Python says it at each fork of a process with a thread, whatever the thread does. `-W` takes the start of the message
as it is: no version before 3.15 reads a pattern there."""


class HostProcess:
    """One process."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.lines: list[str] = []
        """All that it wrote so far."""
        self._process = process
        self._reading = asyncio.create_task(self._read())

    async def _read(self) -> None:
        assert self._process.stdout is not None
        async for line in self._process.stdout:
            self.lines.append(line.decode().rstrip("\n"))

    def said(self, *starts: str) -> list[str]:
        """Its lines that begin so. A library can write others at any moment, which no test is about."""
        return [line for line in self.lines if line.startswith(starts)]

    def signal(self, number: signal.Signals) -> None:
        """Send a signal, as an orchestrator or a terminal does."""
        self._process.send_signal(number)

    @property
    def is_serving(self) -> bool:
        """It said that it serves: it listens to the signals by then."""
        return any("Serving " in line for line in self.lines)

    @property
    def is_over(self) -> bool:
        """The process ended."""
        return self._process.returncode is not None

    async def ended(self) -> int:
        """Wait for its end. The number of a signal that ended it is negative."""
        # Before the limit of the whole test, which would leave the process behind.
        async with asyncio.timeout(20):
            code = await self._process.wait()
        await self._reading
        return code

    async def end(self) -> None:
        """End it, whatever it does."""
        if self._process.returncode is None:
            self._process.kill()
        await self.ended()


@asynccontextmanager
async def running_host(
    platform: Platform, work: Work, *, env: dict[str, str] | None = None, level: str | None = None, **waits: float
) -> AsyncGenerator[HostProcess]:
    """Start a process, and end it with the test. `level` is the one of its own log. `waits` are in seconds."""
    settings = {"work": work, "waits": waits, **({} if level is None else {"level": level})}
    here = {
        "DUALEAI_ENDPOINT": platform.endpoint,
        "DUALEAI_TOKEN": platform.token,
        "HOST_SETTINGS": json.dumps(settings),
        **(env or {}),
    }
    async with running(_SCRIPT, here, "-W", _FORKED) as host:
        yield host


@asynccontextmanager
async def running(script: Path, env: Mapping[str, str], *options: str) -> AsyncGenerator[HostProcess]:
    """Start a script, and end it with the test. `options` are those of Python."""
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-W", "error", *options, script),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, **env},
    )
    host = HostProcess(process)
    try:
        yield host
    finally:
        await host.end()


class Line:
    """The line between a host and the platform."""

    def __init__(self) -> None:
        self.endpoint = ""
        """Where the host finds the platform."""
        self.losses = 0

    def lose_what_is_open(self) -> None:
        """Carry nothing more of the open connections, without a word to either side: a network that goes away."""
        self.losses += 1


@asynccontextmanager
async def line_to(platform: Platform, *, bytes_per_second: float = math.inf) -> AsyncGenerator[Line]:
    """Give a line that carries this many bytes in a second towards the platform."""
    line = Line()

    async def carry(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, wait: float) -> None:
        losses = line.losses
        try:
            while data := await reader.read(16_384):
                if line.losses > losses:
                    continue
                writer.write(data)
                await writer.drain()
                await asyncio.sleep(len(data) * wait)
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def serve(near: asyncio.StreamReader, back: asyncio.StreamWriter) -> None:
        far, there = await asyncio.open_connection("127.0.0.1", urlsplit(platform.endpoint).port)
        await asyncio.gather(carry(near, there, 1 / bytes_per_second), carry(far, back, 0))

    # Little waits on this side: what is on its way is on the line.
    server = await asyncio.start_server(serve, "127.0.0.1", 0, limit=16_384)
    line.endpoint = f"https://localhost:{server.sockets[0].getsockname()[1]}"
    try:
        yield line
    finally:
        server.close()
