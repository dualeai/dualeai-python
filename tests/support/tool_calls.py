"""The end of Duale AI on the connections of the hosts: it says what the test says, and decides nothing.

By itself, it only gives each message the answer that the contract has for it, and checks both against the contract.
Which host gets a call, when a run no longer counts, and whether another one follows are the words of the test.
"""

import asyncio
import json
import secrets
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
from types import EllipsisType
from typing import Final, Literal, TypeAlias, TypeVar

from pydantic import BaseModel, JsonValue, TypeAdapter
from starlette.types import Message, Receive, Send

from dualeai.models.bridge import (
    ToolHostConfirm,
    ToolHostHeartbeat,
    ToolHostHello,
    ToolHostInstruction,
    ToolHostMessage,
    ToolHostRegister,
    ToolHostResult,
    ToolHostUnregister,
    ToolRegistration,
)

M = TypeVar("M", bound=BaseModel)
Sign: TypeAlias = Literal["opened", "ended", "part"]
"""What a connection does beside its messages. `part` is a piece of a long one."""
_GOODBYE: Final = 1000
"""The code of a WebSocket that ends as it should (RFC 6455, 7.4.1)."""

_MESSAGE: Final[TypeAdapter[ToolHostMessage]] = TypeAdapter(ToolHostMessage)
_INSTRUCTION: Final[TypeAdapter[ToolHostInstruction]] = TypeAdapter(ToolHostInstruction)
_PIECE_BYTES: Final = 61_440
"""A message that is not longer travels whole, as text. A longer one travels as binary pieces of this size, and a
shorter one ends it."""


class Link:
    """One connection of a host."""

    def __init__(self, number: int, cut: Callable[[], None]) -> None:
        self.number = number
        """From 1."""
        self.registrations: dict[int, ToolRegistration] = {}
        """Those that Duale AI took."""
        self.is_cut = False
        """What was still on its way is lost."""
        self.said_bytes = 0
        """Of the last message that this side wrote."""
        self._is_closed = False
        self._cut = cut
        self._out: asyncio.Queue[Message] = asyncio.Queue()
        self._pieces = bytearray()

    def say(self, message: Mapping[str, object]) -> None:
        """Send one message, checked."""
        _INSTRUCTION.validate_json(json.dumps(message))
        self.write(message)

    def write(self, message: Mapping[str, object]) -> None:
        """Send anything, also what no version of the SDK knows yet."""
        parts = list(parts_of(message))
        self.said_bytes = sum(len(part.encode() if isinstance(part, str) else part) for part in parts)
        for part in parts:
            self.send(part)

    def send(self, part: str | bytes) -> None:
        """Send a short message, or one piece of a long one."""
        self._out.put_nowait({"type": "websocket.send", "text" if isinstance(part, str) else "bytes": part})

    async def run(self, receive: Receive, send: Send, hear: Callable[[bytes | None], None]) -> bool:
        """Send what is said, and give each message that comes, until the connection ends. `None` for a piece.

        True when the host said goodbye.
        """
        writer = asyncio.create_task(self._write(send))
        try:
            while (message := await receive())["type"] == "websocket.receive":
                if "text" in message:
                    text = message["text"].encode()
                    assert len(text) <= _PIECE_BYTES
                    hear(text)
                    continue
                self._pieces += message["bytes"]
                hear(None)
                if len(message["bytes"]) < _PIECE_BYTES:
                    whole, self._pieces = bytes(self._pieces), bytearray()
                    assert len(whole) > _PIECE_BYTES, "A short one is one text"
                    hear(whole)
                assert len(message["bytes"]) <= _PIECE_BYTES
            return message["code"] == _GOODBYE and not self._is_closed
        finally:
            writer.cancel()

    async def _write(self, send: Send) -> None:
        # The reading sees the same loss.
        with suppress(OSError):
            while True:
                await send(await self._out.get())

    def cut(self) -> None:
        """Lose the network."""
        self.is_cut = True
        self._cut()

    def close(self) -> None:
        """End the connection after what was said."""
        self._is_closed = True
        self._out.put_nowait({"type": "websocket.close"})


def parts_of(message: Mapping[str, object]) -> Iterator[str | bytes]:
    """Give a message as it travels: whole, or in pieces, the last of which can be empty."""
    data = json.dumps(message, ensure_ascii=False).encode()
    if len(data) <= _PIECE_BYTES:
        yield data.decode()
        return
    for at in range(0, len(data) + 1, _PIECE_BYTES):
        yield data[at : at + _PIECE_BYTES]


@dataclass(eq=False)
class Run:
    """One run that the test gave to a host, and what this host said of it."""

    tool_call_id: str
    number: int
    link: Link
    over: str | None = None
    """The test writes here why it no longer counts: the host then reads it in place of `start` and in its receipt."""
    is_confirmed: bool = False
    results: list[dict[str, JsonValue]] = field(default_factory=list)
    """Each one that came. A release is one, and so is one that is sent again."""

    def say(self, kind: str, **more: object) -> None:
        """Send a message about it, on the connection of its offer."""
        self.link.say({"type": kind, "tool_call_id": self.tool_call_id, "run": self.number, **more})


class ToolCalls:
    """What a test says to the hosts of its platform, and what it reads of them."""

    def __init__(self) -> None:
        self.log: list[tuple[int, ToolHostMessage | Sign]] = []
        """What each connection said and did, in order, with the number of the connection."""
        self.written: list[dict[str, JsonValue]] = []
        """The same messages, as the JSON that came."""
        self.sizes: list[int] = []
        """The bytes of each of them."""
        self.ended: set[str] = set()
        """The Tasks that ended: a registration for one of them is taken, then over."""
        self.refusals: dict[str, dict[str, object]] = {}
        """The Agents whose Tools are refused, and why."""
        self.forgets_tools = False
        """Asks once for the Tools of each registration that only names them."""
        self.open_circuits: list[dict[str, object]] = []
        """What each answer to a heartbeat says of the Tools that get no call."""
        self.lost: Counter[str] = Counter()
        """The next answers of each type that get lost."""
        self.is_silent = False
        """Nothing is answered any more, and the connections stay open."""
        self.cuts_hello = False
        """The network goes away at the first message of each connection."""
        self.goodbye_takes = timedelta(0)
        """How long this side takes to answer the goodbye of a host."""
        self.goodbyes: list[bool] = []
        """Whether each host that said goodbye still waited for the answer when it left."""
        self.links: list[Link] = []
        """The open connections."""
        self.opened = 0
        """How many connections were opened so far."""
        self._runs: dict[tuple[str, int], Run] = {}
        self._registered = asyncio.Event()

    # What a test says

    async def offer(
        self,
        tool: str,
        inputs: Mapping[str, JsonValue],
        *,
        task_id: str = "visit-1",
        agent_id: str = "stock-desk",
        limit: timedelta = timedelta(minutes=1),
        started_by: str = "service_account:web-shop",
        corrected_by: tuple[str, ...] = (),
        tool_call_id: str | EllipsisType = ...,
        number: int = 1,
    ) -> Run:
        """Give one run to the host that serves this Agent and this Task, once there is one: to the last that came.

        With an ID, it is one more run of that call.
        """
        async with asyncio.timeout(20):
            while (place := self._place(agent_id, task_id)) is None:
                self._registered.clear()
                await self._registered.wait()
        link, registration = place
        run = Run(secrets.token_hex(32) if tool_call_id is ... else tool_call_id, number, link)
        self._runs[run.tool_call_id, number] = run
        run.say(
            "offer",
            registration=registration,
            task_id=task_id,
            tool_name=tool,
            input=dict(inputs),
            remaining_ms=round(limit.total_seconds() * 1000),
            started_by={"id": started_by},
            corrected_by=[{"id": one} for one in corrected_by],
        )
        return run

    def _place(self, agent_id: str, task_id: str) -> tuple[Link, int] | None:
        for link in reversed(self.links):
            for number, one in link.registrations.items():
                if one.agent_id == agent_id and one.task_id in (None, task_id):
                    return link, number
        return None

    def cut(self) -> None:
        """Lose every connection."""
        for link in list(self.links):
            link.cut()

    def refuse(self, problem: Mapping[str, object]) -> None:
        """End every connection for a reason."""
        for link in list(self.links):
            link.say({"type": "closed", "registration": None, "problem": problem})
            link.close()

    def deny(self, agent_id: str, problem: dict[str, object]) -> None:
        """Take the right on one Agent away from every token."""
        self.refusals[agent_id] = problem
        for link in self.links:
            for one in list(link.registrations.values()):
                if one.agent_id == agent_id:
                    self._close(link, one, problem)

    def end_task(self, task_id: str) -> None:
        """End a Task: Duale AI then ends what was offered to it alone, whoever reads it."""
        self.ended.add(task_id)
        for link in self.links:
            for one in list(link.registrations.values()):
                if one.task_id == task_id and not self.is_silent:
                    self._close(link, one, None)

    # What a test reads

    def said(self, kind: type[M]) -> list[M]:
        """The messages of one type that came, in order."""
        return [message for _, message in self.log if isinstance(message, kind)]

    @property
    def kinds(self) -> list[str]:
        """The name of each message and of each sign, in order."""
        return [one if isinstance(one, str) else one.type for _, one in self.log]

    @property
    def registered(self) -> int:
        """How many registrations count now."""
        return sum(len(link.registrations) for link in self.links)

    # The connections

    async def serve(self, receive: Receive, send: Send, cut: Callable[[], None]) -> bool:
        """Talk with one host. True when it said goodbye."""
        self.opened += 1
        link, is_known = Link(self.opened, cut), False
        self.links.append(link)
        self.log.append((link.number, "opened"))

        def hear(text: bytes | None) -> None:
            nonlocal is_known
            if link.is_cut:
                return
            if text is None:
                self.log.append((link.number, "part"))
                return
            message = _MESSAGE.validate_json(text)
            # Only a result can hold one.
            assert isinstance(message, ToolHostResult) or b"\\u0000" not in text
            assert isinstance(message, ToolHostHello) is not is_known, "The first message is hello, and no other one"
            is_known = True
            self.log.append((link.number, message))
            self.written.append(json.loads(text))
            self.sizes.append(len(text))
            if not self.is_silent:
                self._answer(link, message)

        try:
            return await link.run(receive, send, hear)
        finally:
            self.links.remove(link)
            self.log.append((link.number, "ended"))

    def _answer(self, link: Link, message: ToolHostMessage) -> None:
        match message:
            case ToolHostHello() if self.cuts_hello:
                link.cut()
            case ToolHostHello():
                self._register(link, message.registrations)
                for one in message.runs:
                    run = self._runs[one.tool_call_id, one.run]
                    # The host sends the result of the others again, and the receipt is the answer.
                    if not run.results:
                        self._let_start(link, run)
            case ToolHostRegister():
                self._register(link, message.registrations)
            case ToolHostUnregister():
                link.registrations.pop(message.registration, None)
            case ToolHostConfirm():
                run = self._runs[message.tool_call_id, message.run]
                run.is_confirmed = True
                self._let_start(link, run)
            case ToolHostResult():
                run = self._runs[message.tool_call_id, message.run]
                run.results.append(message.result.model_dump(mode="json"))
                named = {"tool_call_id": run.tool_call_id, "run": run.number}
                self._say(link, {"type": "receipt", **named, "refused_because": run.over})
            case ToolHostHeartbeat():
                self._say(link, {"type": "heartbeat", "number": message.number, "open_circuits": self.open_circuits})

    def _let_start(self, link: Link, run: Run) -> None:
        named = {"tool_call_id": run.tool_call_id, "run": run.number}
        self._say(
            link, {"type": "start", **named} if run.over is None else {"type": "stop", **named, "reason": run.over}
        )

    def _register(self, link: Link, registrations: list[ToolRegistration]) -> None:
        for one in registrations:
            if one.agent_id in self.refusals:
                self._close(link, one, self.refusals[one.agent_id])
                continue
            tools_id = one.tools_id or secrets.token_hex(8)
            if one.tools is None and self.forgets_tools:
                tools_id = None
            else:
                link.registrations[one.registration] = one
                self._registered.set()
            self._say(link, {"type": "registered", "registration": one.registration, "tools_id": tools_id})
            if one.task_id in self.ended:
                self._close(link, one, None)

    def _close(self, link: Link, one: ToolRegistration, problem: Mapping[str, object] | None) -> None:
        link.registrations.pop(one.registration, None)
        self._say(link, {"type": "closed", "registration": one.registration, "problem": problem})

    def _say(self, link: Link, message: dict[str, object]) -> None:
        kind = str(message["type"])
        if self.lost[kind] > 0:
            self.lost[kind] -= 1
        else:
            link.say(message)
