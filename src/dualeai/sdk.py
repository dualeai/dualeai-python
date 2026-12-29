"""The client: `create_sdk()` and what it gives."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from os import PathLike
from types import EllipsisType, TracebackType
from typing import Literal, Never, Self, overload

from pydantic import JsonValue
from typing_extensions import TypeForm, TypeVar

from dualeai._platform_token import CREDENTIAL_TIMING, Credentials
from dualeai.config import Settings
from dualeai.context import TIMING, Contexts, Timing
from dualeai.events.http_transport import HttpTransport
from dualeai.libraries import LibrariesClient
from dualeai.response import AgentResponse, Priority, Shared, checked_task_id, hand_over
from dualeai.result_schema import result_reader
from dualeai.tools.host import ToolHost
from dualeai.types import FileInput, ResultWord, RoutingPolicy

T = TypeVar("T")
FunctionT = TypeVar("FunctionT", bound=Callable[..., object])


class DualeAISDK:
    """A client of Duale AI. `create_sdk()` makes it, and `create_mock_sdk()` of `dualeai.testing` for a test."""

    def __init__(self, contexts: Contexts) -> None:
        self._contexts = contexts
        self._tools = ToolHost()
        self._shared = Shared(contexts, self._tools)
        self.libraries = LibrariesClient(contexts)
        """The Libraries that the service account can access."""

    # `TypeForm[T]` stands alone in its overload: in a union, mypy refuses `result=int | None`. Only a text can be sent
    # while it is written, so the two other forms refuse `streaming=True`.
    @overload
    async def ask(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: ResultWord | None = None,
        streaming: bool | None = None,
    ) -> AgentResponse: ...
    @overload
    async def ask(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: Mapping[str, object],
        streaming: Literal[False] | None = None,
    ) -> AgentResponse[JsonValue]: ...
    @overload
    async def ask(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: TypeForm[T],
        streaming: Literal[False] | None = None,
    ) -> AgentResponse[T]: ...
    async def ask(
        self,
        objective: str,
        *,
        task_id: str | None = None,
        deadline: datetime | None = None,
        priority: Priority | None = None,
        routing: RoutingPolicy | None = None,
        files: Sequence[FileInput] | None = None,
        result: object = None,
        streaming: bool | None = None,
    ) -> AgentResponse[object]:
        """Delegate a Task. Returns when Duale AI has accepted it: from then on, your process can end without losing it.

        A Task that fails raises in `result()`, not here. When `asyncio.timeout()` ends this call, the Task can have
        started: choose the `task_id` yourself, and the same request finds it.

        Args:
            objective: What you want, with its limits and all that the work needs to know.
            task_id: Your own ID, of 10 to 128 letters, digits, "_" or "-". For 30 days, the same ID gives back the
                first Task, even when the request has changed, and never starts a second one. Default: a random one.
            deadline: When the Task must end, with a time zone: `datetime.now(UTC) + timedelta(minutes=10)`. Default: in
                30 minutes. A time closer than 3 minutes, or later than 30 days, becomes that limit without an error.
            priority: `"fast"` waits less, at the fast price. Default: `"standard"`.
            routing: What weighs in the choice of a model.
            files: `ask()` sends them and waits until Duale AI can read them, which can take minutes. They stay in a
                Library that later Tasks of the same Agent can read, until someone deletes them.
            result: The type of the result, such as `list[str]` or a model of pydantic, a JSON Schema, or the form of a
                text, such as `"markdown"`. Default: `"text"`, which holds hidden characters that mark it as written by
                software. The other forms have none.
            streaming: Sends the text while it is written, for plain text and `"markdown"`. Default: `False`: only
                the final text comes.
        """
        return await hand_over(
            self._shared,
            None,
            objective,
            result_reader(result),
            task_id=task_id,
            deadline=deadline,
            priority=priority,
            routing=routing,
            files=files,
            streaming=streaming,
        )

    @overload
    def open_task(self, task_id: str, *, result: ResultWord | None = None) -> AgentResponse: ...
    @overload
    def open_task(self, task_id: str, *, result: Mapping[str, object]) -> AgentResponse[JsonValue]: ...
    @overload
    def open_task(self, task_id: str, *, result: TypeForm[T]) -> AgentResponse[T]: ...
    def open_task(self, task_id: str, *, result: object = None) -> AgentResponse[object]:
        """Open a Task by its ID, and send nothing: a wrong ID, such as the ID of another Agent's Task, gives no error.

        Give the `result` of the request to get the same type back. A Task opened this way never calls your functions:
        for that, send the same request again, with the same `task_id`.
        """
        return AgentResponse(self._shared, checked_task_id("open_task()", task_id), result_reader(result))

    def tool(
        self, *function: Never, description: str, timeout: timedelta, name: str | None = None
    ) -> Callable[[FunctionT], FunctionT]:
        """Declare a function for the Tasks of this client to call.

        Do it before `ask()`, and keep the event loop of `ask()` running until the Task ends: give one `asyncio.run()`
        both `ask()` and `result()`.

        The model never reads the docstring: describe a parameter with `Annotated[str, Field(description="…")]`, from
        pydantic. The SDK checks the inputs against the types of the parameters. A parameter of the type `ToolContext`
        gets the call itself.

        A `def` runs in a thread of its own. An `async def` runs in your event loop, so it must never block.
        The function returns text, a value that JSON can hold, a model of pydantic, a dataclass, or nothing. When it
        raises, the model reads the name and the message of the error: keep secrets out of both.

        Your process is then an SDK Tool Host. The last one to offer functions to an Agent replaces those of the others:
        use one Agent for each set of functions, in each environment.

        Args:
            function: Nothing: this goes above a function.
            description: What the function does and when to call it, for the model.
            timeout: How long the Task waits for the function, one hour at most. The model then reads that no answer
                came. A call also ends shortly before the `deadline` of its Task.
            name: The name that the model reads. Default: the one of the function.
        """
        # `*function` takes what is given without a name, so that `sdk.tool(look, description=…, timeout=…)` is refused
        # with how to write it, by the type checkers too.
        if len(function) > 0:
            raise TypeError('tool() goes above a function: @sdk.tool(description="…", timeout=timedelta(seconds=5)).')

        def declare(run: FunctionT) -> FunctionT:
            self._tools.declare(run, name=name, description=description, timeout=timeout)
            return run

        return declare

    async def close(self) -> None:
        """End every call that still waits, and refuse new ones for good. Stops no Task. `async with` does it for you.

        In this order: no new call, 20 seconds for the functions that run in this event loop, an answer for those that
        did not finish, the end of every wait with a `DualeAIConnectionError`, then the connections.
        """
        self._contexts.refuse()
        context = self._contexts.here()
        try:
            if context is not None:
                await self._tools.close(context)
        finally:
            await self._contexts.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        await self.close()


def create_sdk(
    *,
    token: str | EllipsisType | None = ...,
    agent_id: str | EllipsisType | None = ...,
    endpoint: str | EllipsisType = ...,
    trusted_roots_file: str | PathLike[str] | EllipsisType = ...,
) -> DualeAISDK:
    """Make a client, without connecting: the first call reads the environment and connects. A wrong option raises here.

    One client serves your whole process, in each event loop and thread: make it once, at the top of a module.

    Args:
        token: The service token that signs the SDK in. Without this option, the SDK reads `DUALEAI_TOKEN` at the first
            call. When the option is there and its value is `None` or empty, the first call is refused: a customer whose
            token is missing never acts with yours.
        agent_id: The ID of the Agent that does the Tasks, such as `"invoice-review"`. For a second Agent, make a second
            client. Leave it out when you only use Libraries. Default: `DUALEAI_AGENT_ID`, then the ID of the token's
            service account: only the account supplied with an Agent has the ID of this Agent. `None` or an empty text
            is refused as for `token`.
        endpoint: The https address, without a path, that your administrator gives you. Default: `DUALEAI_ENDPOINT`,
            then Duale AI's own address.
        trusted_roots_file: For an installation of your own, the file of its root public keys, which its administrator
            gives you. The SDK reads it here, then uses the key of a service only when one of them signed it, in place
            of the roots of Duale AI. It needs `endpoint` or `DUALEAI_ENDPOINT`. Default:
            `DUALEAI_TRUSTED_ROOTS_FILE`, then the roots of Duale AI, which come with the SDK.
    """
    return connected_sdk(
        token=token, agent_id=agent_id, endpoint=endpoint, trusted_roots_file=trusted_roots_file, timing=TIMING
    )


def connected_sdk(
    *,
    token: str | EllipsisType | None,
    agent_id: str | EllipsisType | None,
    endpoint: str | EllipsisType,
    trusted_roots_file: str | PathLike[str] | EllipsisType,
    timing: Timing,
) -> DualeAISDK:
    """Do `create_sdk()` with the waits of `timing`, so that a test waits less than a real call. Not exported."""
    settings = Settings(token=token, agent_id=agent_id, endpoint=endpoint, trusted_roots_file=trusted_roots_file)

    def connect() -> HttpTransport:
        config = settings.read()
        credentials = Credentials(config.endpoint, config.token, CREDENTIAL_TIMING)
        return HttpTransport(config.endpoint, credentials, config.agent_id, config.roots)

    return DualeAISDK(Contexts(connect, timing))
