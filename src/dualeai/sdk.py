"""The client: `create_sdk()` and what it gives."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from os import PathLike
from types import EllipsisType, TracebackType
from typing import Final, Literal, Never, Self, overload

from pydantic import JsonValue
from typing_extensions import TypeForm, TypeVar

from dualeai._platform_token import CREDENTIAL_TIMING, Credentials
from dualeai.config import Settings
from dualeai.context import TIMING, Contexts, Timing
from dualeai.events.http_transport import HttpTransport
from dualeai.exceptions import ConfigurationError
from dualeai.libraries import LibrariesClient
from dualeai.response import AgentResponse, Priority, Shared, checked_task_id, hand_over
from dualeai.result_schema import result_reader
from dualeai.tools.host import ConnectedHost, ToolHost
from dualeai.types import FileInput, ResultWord, RoutingPolicy

T = TypeVar("T")
FunctionT = TypeVar("FunctionT", bound=Callable[..., object])

_MOST_AT_ONCE: Final = 100
"""The calls of the functions at once, unless the developer, who knows what the process can bear, says how many."""


class DualeAISDK:
    """A client of Duale AI. `create_sdk()` makes it, and `create_mock_sdk()` of `dualeai.testing` for a test."""

    def __init__(self, contexts: Contexts, tools: ToolHost) -> None:
        self._contexts = contexts
        self._tools = tools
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

        With declared functions, Duale AI takes them first: when it refuses one, or gives no answer in 30 seconds, this
        raises as `serve_tools()` does. A Task that fails raises in `result()`, not here. When `asyncio.timeout()` ends
        this call, the Task can have started: choose the `task_id` yourself, and the same request finds it.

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

        Give the `result` of the request to get the same type back. A Task opened this way calls your functions only
        while `serve_tools()` runs: otherwise, send the same request again, with the same `task_id`.
        """
        return AgentResponse(self._shared, checked_task_id("open_task()", task_id), result_reader(result))

    def tool(
        self, *function: Never, description: str, timeout: timedelta, name: str | None = None
    ) -> Callable[[FunctionT], FunctionT]:
        """Declare a function for the Tasks of the Agent to call.

        Do it before `ask()`, whose Task can then call it, or before `serve_tools()`, for every Task of the Agent. With
        `ask()` alone, keep its event loop running until the Task ends: give one `asyncio.run()` both `ask()` and
        `result()`.

        The model never reads the docstring: describe a parameter with `Annotated[str, Field(description="…")]`, from
        pydantic. The SDK checks the inputs against the types of the parameters. A parameter of the type `ToolContext`
        gets the call itself.

        A `def` runs in a thread of its own. An `async def` runs in your event loop, so it must never block.
        The function returns text, a value that JSON can hold, a model of pydantic, a dataclass, or nothing. When it
        raises, the model reads the name and the message of the error: keep secrets out of both. On a host that cannot
        do the work, it raises a `TryAnotherHost`.

        A declaration that cannot be offered raises a `TypeError`, which says what to correct.

        Your process is then an SDK Tool Host. Every Task of an Agent sees the functions of all its hosts: use an Agent
        of its own for each environment, and for each developer.

        Args:
            function: Nothing: this goes above a function.
            description: What the function does and when to call it, for the model: 1,024 characters at most.
            timeout: How long the Task waits for the answer, one hour at most, the wait for a host and every run
                included. The model then reads that no answer came. A call also ends shortly before the `deadline` of
                its Task.
            name: 64 letters, digits, "_" or "-" at most. The model reads another name, which Duale AI makes from this
                one. Default: the name of the function.
        """
        # `*function` takes what is given without a name, so that `sdk.tool(look, description=…, timeout=…)` is refused
        # with how to write it, by the type checkers too.
        if len(function) > 0:
            raise TypeError('tool() goes above a function: @sdk.tool(description="…", timeout=timedelta(seconds=30)).')

        def declare(run: FunctionT) -> FunctionT:
            self._tools.declared.declare(run, name=name, description=description, timeout=timeout)
            return run

        return declare

    async def serve_tools(self) -> None:
        """Serve the declared functions to every Task of the Agent, whoever starts it.

        It goes on until SIGTERM, Ctrl+C or `close()`. Run it in as many processes as you want: Duale AI gives each call
        to one of them. After a signal, the functions that run get 8 seconds, then other hosts get their calls, and this
        returns. A second signal ends the process at once. Python gives the signals to the main thread alone: in another
        one, end this with `close()`.

        Raises a `DualeAIAuthError` when Duale AI refuses the token or the Agent, at the start or later, a
        `BusinessError` when it refuses a function, and a `DualeAIConnectionError` when it does not answer during the
        first 30 seconds, or when the clock of this machine is wrong. A later outage raises nothing: this connects again
        by itself. Raises a `ConfigurationError` without a token or a declared function, with functions that are too
        large together, when it runs already, or when the SDK cannot trust or read the key of the endpoint, at the start
        or later.
        """
        await self._tools.serve(await self._contexts.current(task_id=None))

    async def close(self) -> None:
        """End every call that still waits, and refuse new ones for good. Stops no Task. `async with` does it for you.

        In this order: no new call, 20 seconds for the functions that run, another host for the calls of those that did
        not finish, the end of every wait with a `DualeAIConnectionError`, then the connections.
        """
        self._contexts.refuse()
        try:
            await self._tools.close(self._contexts.timing.close)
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
    max_concurrent_tools: int = _MOST_AT_ONCE,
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
        max_concurrent_tools: How many calls of your functions can run at once in this process, a whole number from 1.
            Several clients with the same token share the smallest of theirs. Lower it to what your database can take.
            Default: 100.
    """
    return connected_sdk(
        token=token,
        agent_id=agent_id,
        endpoint=endpoint,
        trusted_roots_file=trusted_roots_file,
        max_concurrent_tools=max_concurrent_tools,
        timing=TIMING,
    )


def connected_sdk(
    *,
    token: str | EllipsisType | None,
    agent_id: str | EllipsisType | None,
    endpoint: str | EllipsisType,
    trusted_roots_file: str | PathLike[str] | EllipsisType,
    max_concurrent_tools: int,
    timing: Timing,
) -> DualeAISDK:
    """Do `create_sdk()` with the waits of `timing`, so that a test waits less than a real call. Not exported."""
    settings = Settings(token=token, agent_id=agent_id, endpoint=endpoint, trusted_roots_file=trusted_roots_file)
    # A `bool` is an `int` for Python, and a setting of the environment is a text.
    if type(max_concurrent_tools) is not int or max_concurrent_tools < 1:
        raise ConfigurationError('"max_concurrent_tools" takes a whole number from 1.')

    def connect() -> HttpTransport:
        config = settings.read()
        credentials = Credentials(config.endpoint, config.token, CREDENTIAL_TIMING)
        return HttpTransport(config.endpoint, credentials, config.agent_id, config.roots, names_file=True)

    return DualeAISDK(Contexts(connect, timing), ConnectedHost(max_concurrent_tools, settings.read, timing.host))
