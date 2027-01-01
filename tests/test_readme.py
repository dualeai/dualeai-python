"""The README and the examples run as they are written, against the platform of the tests.

Each example runs in a process of its own. The other blocks of the README run here: each section alone, after the first
example, as the README says.
"""

import ast
import asyncio
import builtins
import importlib
import inspect
import json
import os
import re
import signal
import sys
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import packages_distributions
from pathlib import Path
from textwrap import indent
from types import FunctionType, ModuleType
from typing import Final, TypeAlias

import aiohttp
import pytest
from fastapi import HTTPException
from packaging.requirements import Requirement
from pydantic import JsonValue

from dualeai import DualeAIConnectionError, ToolContext
from tests.support.agent import PlayedAgent
from tests.support.host_process import running
from tests.support.libraries import DOCUMENTS, LIBRARY, Libraries
from tests.support.live_task import LLM_COSTS, TASKS, LiveTask, status_path, until
from tests.support.platform import Platform, Received, Reply, problem

PACKAGE: Final = Path(__file__).parents[1]
README: Final = (PACKAGE / "README.md").read_text()
EXAMPLES: Final = sorted((PACKAGE / "examples").rglob("*.py"))
SERVED: Final = PACKAGE / "examples" / "serve_tools" / "tools.py"
"""The scripts beside it import it, so it names no package."""
FIRST: Final = "Run a first Task"
UUID: Final = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


# What the README holds


@dataclass
class Block:
    """One block of Python, as a reader copies it."""

    section: str
    line: int
    """Where its code begins."""
    code: str
    output: str | None = None
    """What the README says that it prints."""

    @property
    def is_host(self) -> bool:
        """It is a file of its own, which runs until it is told to stop."""
        return "serve_tools()" in self.code


def blocks_of(text: str) -> list[Block]:
    """Give the blocks of Python."""
    blocks: list[Block] = []
    for found in re.finditer(r"^( *)(```|~~~)(.*)\n((?s:.*?))^ *\2$", text, re.MULTILINE):
        before, code = text[: found.start()], found[4]
        line = text[: found.start(4)].count("\n") + 1
        if (found[1], found[3]) == ("", "python"):
            section = re.findall(r"^## (.+)$", before, re.MULTILINE)[-1]
            blocks.append(Block(section, line, code))
        elif found[3] == "text":
            assert blocks, f"line {line}: an output follows the block that prints it"
            assert blocks[-1].output is None, f"line {line}: a block prints one output"
            blocks[-1].output = code
        else:
            # Under any other name, a block of Python would never run.
            assert found[3] in ("bash", "js", "markdown"), f"line {line}: a block of Python is a ```python"
    return blocks


BLOCKS: Final = blocks_of(README)
[MOCKED, LIVE] = [block for block in BLOCKS if block.section == FIRST]
"""The first example, and its two lines that make it live."""
[TOOLS] = [block for block in BLOCKS if "def declare_tools(" in block.code]
"""The file `tools.py`, which other blocks import."""
[REFUND] = [block for block in BLOCKS if "def refund_order(" in block.code]
"""The second Tool of `tools.py`."""
SECTIONS: Final = list(dict.fromkeys(block.section for block in BLOCKS if block.section != FIRST))


@pytest.mark.parametrize("name", ["py", "python3", "pycon", ""])
def test_a_block_of_python_cannot_stay_out_under_another_name(name: str) -> None:
    with pytest.raises(AssertionError, match="line 4: a block of Python is a ```python"):
        blocks_of(f"## Title\n\n```{name}\n1 / 0\n```\n")


# What the Agent does


class Agent(PlayedAgent):
    """Plays one of the scripts below."""

    def __init__(self, platform: Platform) -> None:
        super().__init__(platform)
        self.output = ""
        """What the example printed so far."""
        self.libraries = Libraries(platform)
        self.libraries.look = lambda document: setattr(document, "status", "ready")
        platform.on("libraries", "GET", re.compile(rf"^{DOCUMENTS}/"), self._document)
        platform.on("libraries", "PATCH", re.compile(rf"/{LIBRARY}$"), self._change)

    async def play(self, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        await SCRIPTS[str(body["objective"]).partition("\n")[0]](self, task, body)

    def _document(self, request: Received) -> Reply:
        [document] = [one for one in self.libraries.documents if request.path.endswith(one.document_id)]
        document.status = "ready"
        return Reply(200, document.listed())

    def _change(self, request: Received) -> Reply:
        assert isinstance(request.body, dict)
        same = self.libraries.create(Received("", "", "", {}, {"path": self.libraries.paths.pop()}, "")).json
        assert isinstance(same, dict)
        return Reply(200, same | request.body)


Script: TypeAlias = Callable[[Agent, LiveTask, Mapping[str, JsonValue]], Awaitable[object]]


def failure(code: str, *, retryable: bool = False) -> dict[str, object]:
    return {"type": "task.error", "data": problem(500, code, "This Task failed.", retryable=retryable)}


def says(text: str, *pieces: str) -> Script:
    """Write each piece when the example has printed those before, then end with the final text."""

    async def script(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        written = ""
        for piece in pieces:
            task.write(piece)
            written += piece
            await until(lambda so_far=written: so_far in agent.output)
        task.complete(text)

    return script


def gives(value: JsonValue) -> Script:
    """End with data."""

    async def script(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        task.complete(None, value)

    return script


async def compares_two_files(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
    files = body["attachments"]
    assert isinstance(files, list)
    named = [(one["filename"], one["description"]) for one in files if isinstance(one, dict)]
    assert named == [("2025.pdf", "Contract in force"), ("2026.pdf", "Proposed contract")]
    # The files travel side by side, so they arrive in any order.
    assert {(one.filename, one.content) for one in agent.libraries.documents} == {
        ("2025.pdf", b"2025.pdf"),
        ("2026.pdf", b"2026.pdf"),
    }
    task.complete("The notice period.")


async def reads_the_stock(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
    assert await agent.call(task, "lookup_stock", {"sku": "chair-01"}) == {"sku": "chair-01", "available": 8}
    task.complete("No: 8 are left.")


async def refunds_twice(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
    asked = [("user:ana", "1042"), ("user:ana", "1042"), ("user:ana", "9999"), ("user:ben", "1042")]
    answers = [await agent.call(task, "refund_order", {"order_id": order}, started_by=who) for who, order in asked]
    task.complete("\n".join(map(str, answers)))


async def reads_the_order(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
    whose = "service_account:stock-desk"
    task.complete(str(await agent.call(task, "read_order", {"order_id": "1042"}, started_by=whose)))


def drafts(order: str) -> Script:
    """Answer about one order. The first try fails for order 1043, and every one for order 1044."""

    async def script(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        if body["task_id"] == "order-1043-late-reply-1" or order == "1044":
            task.send(failure("LLM_PROVIDERS_UNAVAILABLE", retryable=order == "1043"))
        else:
            task.complete(f"Reply {order}")

    return script


async def uses_the_shop(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
    name, inputs = {
        "How": ("lookup_stock", {"sku": "sku-widget"}),
        "Use": ("lookup_stock", {"sku": "sku-widget"}),
        "Reserve": ("reserve_units", {"sku": "sku-widget", "units": 5, "order_id": "42"}),
        "Set": ("adjust_price", {"sku": "sku-gadget", "price_cents": 90_000}),
    }[str(body["objective"]).split()[0]]
    # A model can ask twice for the same thing.
    task.complete("\n".join([json.dumps(await agent.call(task, name, inputs)) for _ in range(2)]))


DECISION: Final[JsonValue] = {"supplier": "Supplier B", "reason": "It delivers within 4 weeks."}
OUTCOME: Final[JsonValue] = {
    "status": "completed",
    "public_error_code": None,
    "started_at": "2026-12-28T09:30:00.25Z",
    "ended_at": "2026-12-28T09:32:00Z",
    "task_time_seconds": 119,
    "observed_at": "2026-12-28T09:33:00Z",
}
COSTS: Final[JsonValue] = {
    "tasks": [
        {
            "result": "found",
            "task": {"agent_id": "stock-desk", "task_id": "order-1042-supplier"},
            "cost_by_currency": [{"currency": "USD", "total_cost": 0.62, "categories": []}],
        }
    ]
}
SCRIPTS: Final[dict[str, Script]] = {
    # The README
    "Recommend one supplier for 500 office chairs that we need in 4 weeks.": gives(DECISION),
    "Recommend one supplier:": gives(DECISION),
    "List the invoices in this message: INV-7, of 1250.50 euros, is due on 15 January 2027. "
    "INV-8, of 90 euros, is due one week later.": gives(
        {
            "value": [
                {"number": "INV-7", "due": "2027-01-15", "total": "1250.50"},
                {"number": "INV-8", "due": "2027-01-22", "total": 90},
            ]
        }
    ),
    "Compare the warranty terms of the three largest makers of office chairs.": says("Five years, ten, and twelve."),
    "Write a short description of a folding desk.": says("A desk that folds."),
    "Which clauses changed between these two contracts?": compares_two_files,
    "Draft a reply to the late delivery of order 1042.": drafts("1042"),
    "Draft a reply to the late delivery of order 1043.": drafts("1043"),
    "Draft a reply to the late delivery of order 1044.": drafts("1044"),
    "Can we ship 12 units of chair-01 today?": reads_the_stock,
    # The tests of its functions
    "Refund orders.": refunds_twice,
    "What do we sell?": says("Chairs."),
    # The examples
    "Write a short poem.": says("Roses are red.", "Roses ", "are blue"),
    "Tell a short story about a person and a robot who work together.": says("They built a desk.", "They built"),
    "Write a three-sentence story about a friendly robot.": says("A robot waved. It smiled. It left."),
    "Add a princess, then give a title and exactly three sentences.": gives(
        {"title": "The princess", "sentences": ["A robot waved.", "A princess smiled.", "They left."]}
    ),
    "Use lookup_stock to report the units available for sku-widget.": uses_the_shop,
    "How many units of sku-widget are in stock?": uses_the_shop,
    "Reserve 5 units of sku-widget for order 42, then say how many are left.": uses_the_shop,
    "Set the price of sku-gadget to 90000 cents.": uses_the_shop,
    "What is the state of order 1042?": reads_the_order,
    "Summarize the attached document and list its main sections.": says("One section."),
}


@pytest.fixture
async def agent(platform: Platform) -> AsyncIterator[Agent]:
    one = Agent(platform)
    yield one
    one.end()


# What the README leaves to the reader

OWNERS: Final[dict[str, str]] = {}
PAID: Final[list[str]] = []


async def save_owner(task_id: str, person_id: str) -> None:
    OWNERS[task_id] = person_id


async def owns_task(person_id: str, task_id: str) -> bool:
    return OWNERS.get(task_id) == person_id


async def customer_of(ctx: ToolContext) -> str | None:
    """Find the visitor by the Task when the website started it, and anybody else by their own ID."""
    if ctx.started_by.id == "service_account:web-shop":
        return OWNERS.get(ctx.task_id)
    return ctx.started_by.id.removeprefix("user:")


async def has_ordered(person_id: str, order: str) -> bool:
    return (person_id, order) == ("ana", "1042")


async def pay_once(key: str, order: str) -> None:
    if key not in PAID:
        PAID.append(key)


THEIRS: Final = (save_owner, owns_task, customer_of, has_ordered, pay_once)


def tools_file() -> str:
    """The file `tools.py`, with both Tools in `declare_tools()`."""
    imports, function = REFUND.code.split("\n\n\n")
    return f"{imports}\n{TOOLS.code}\n{indent(function, '    ')}"


# The first example


async def ran(
    *command: str | Path, env: Mapping[str, str] | None = None, agent: Agent | None = None
) -> tuple[str, str]:
    """Run a command to its end. Give what it printed, and its log, with one name for each random ID."""
    running = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "PYTHONUNBUFFERED": "1", **(env or {})},
    )
    assert running.stdout is not None
    assert running.stderr is not None
    log = asyncio.create_task(running.stderr.read())
    printed = ""
    async for line in _pieces(running.stdout):
        printed += line
        if agent is not None:
            agent.output = printed
    assert (await running.wait(), printed) == (0, printed), (await log).decode()
    return UUID.sub("ID", printed), (await log).decode()


async def _pieces(stream: asyncio.StreamReader) -> AsyncIterator[str]:
    while piece := await stream.read(4096):
        yield piece.decode()


def settings(platform: Platform) -> dict[str, str]:
    """What the README says to export."""
    return {
        "DUALEAI_ENDPOINT": platform.endpoint,
        "DUALEAI_TOKEN": platform.token_of("nightly-orders"),
        "DUALEAI_AGENT_ID": "stock-desk",
    }


def shown(block: Block) -> str:
    assert block.output is not None
    return UUID.sub("ID", block.output)


def live_quickstart() -> str:
    """The first example, with the two lines that make it live."""
    [imported, made] = LIVE.code.strip().split("\n\n")
    quickstart = re.sub(r"^from dualeai\.testing import create_mock_sdk$", imported, MOCKED.code, flags=re.MULTILINE)
    return re.sub(r"^sdk = .*$", made, quickstart, flags=re.MULTILINE)


async def test_the_first_example_prints_what_the_readme_shows_without_a_token(tmp_path: Path) -> None:
    quickstart = tmp_path / "quickstart.py"
    quickstart.write_text(MOCKED.code)
    assert await ran(sys.executable, "-W", "error", quickstart) == (shown(MOCKED), "")


async def test_two_other_lines_and_a_token_make_the_first_example_live(
    tmp_path: Path, platform: Platform, agent: Agent
) -> None:
    quickstart = tmp_path / "quickstart.py"
    quickstart.write_text(live_quickstart())
    assert await ran(sys.executable, "-W", "error", quickstart, env=settings(platform)) == (shown(MOCKED), "")
    assert len(agent.asked) == 1


async def test_a_coding_assistant_reads_the_readme_of_the_installed_version() -> None:
    command = re.search(r"^`python -c \"(.+)\"`$", README, re.MULTILINE)
    assert command is not None
    printed, _ = await ran(sys.executable, "-c", command[1])
    assert printed.startswith("# Duale AI Python SDK\n")


# The other blocks


class Reader:
    """Copies the blocks of a section after the first example, and runs each one."""

    def __init__(self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, platform: Platform) -> None:
        self.module = ModuleType("readme")
        """What the blocks define."""
        self.said = ""
        """What the last block printed."""
        self._capsys = capsys
        self._monkeypatch = monkeypatch
        self._settings = settings(platform)
        vars(self.module)["__builtins__"] = builtins
        for function in THEIRS:
            setattr(self.module, function.__name__, function)

    async def read(self, section: str) -> ModuleType:
        """Run one section, and compare what it prints with what the README shows."""
        for block in [MOCKED, LIVE, *(block for block in BLOCKS if block.section == section)]:
            await self.run(block)
        return self.module

    async def run(self, block: Block) -> None:
        if block is TOOLS or block is REFUND:
            return  # In `tools.py`
        if block.is_host:
            await self._serve(block)
            return
        for name, value in self._settings.items():
            self._monkeypatch.setenv(name, value)
        before = set(vars(self.module))
        # Each line keeps its number, so that a fault names the one of the README.
        code = compile("\n" * (block.line - 1) + block.code, "README.md", "exec", ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        await self._call(FunctionType(code, vars(self.module)))
        for name in vars(self.module).keys() - before:
            if name.startswith("test_"):
                await self._call(getattr(self.module, name))
        self.said = UUID.sub("ID", self._capsys.readouterr().out)
        if block.output is not None:
            assert self.said == shown(block)

    async def _serve(self, block: Block) -> None:
        """Run a host as the file that it is, until the signal of the README."""
        script = Path("host.py")
        await asyncio.to_thread(script.write_text, block.code)
        async with running(script, self._settings) as host:
            await until(lambda: host.is_serving)
            host.signal(signal.SIGTERM)
            assert await host.ended() == 0

    async def _call(self, function: FunctionType) -> None:
        # As in a script, no event loop runs around a block that waits for nothing: it can call `asyncio.run()`.
        await (function() if inspect.iscoroutinefunction(function) else asyncio.to_thread(function))


@pytest.fixture
async def reader(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: Platform,
    agent: Agent,
) -> AsyncIterator[Reader]:
    monkeypatch.chdir(tmp_path)
    for name in ("2025.pdf", "2026.pdf"):
        (tmp_path / name).write_text(name)
    (tmp_path / "tools.py").write_text(tools_file())
    monkeypatch.syspath_prepend(tmp_path)
    vars(importlib.import_module("tools")).update({function.__name__: function for function in THEIRS})
    LiveTask(platform, "order-1042-supplier").complete(None, DECISION)
    platform.on("analytics", "GET", status_path("order-1042-supplier"), lambda _: Reply(200, OUTCOME))
    platform.on("analytics", "POST", LLM_COSTS, lambda _: Reply(200, COSTS))
    OWNERS.clear()
    PAID.clear()
    one = Reader(capsys, monkeypatch, platform)
    yield one
    await one.module.sdk.close()


@pytest.mark.parametrize("section", SECTIONS)
async def test_each_section_runs_after_the_first_example(reader: Reader, section: str) -> None:
    await reader.read(section)


async def test_the_types_of_the_blocks_are_right(tmp_path: Path) -> None:
    lines = [""] * README.count("\n")
    lines[0] = f"from tests.test_readme import {', '.join(function.__name__ for function in THEIRS)}"
    section = FIRST
    modules = [tmp_path / "README.py"]
    for block in BLOCKS:
        if block.is_host or block is TOOLS:
            modules.append(tmp_path / f"line_{block.line}.py")
            modules[-1].write_text(block.code)
            continue
        if block.section != section:
            # On the line of the fence. Each section stands alone.
            section, lines[block.line - 2] = block.section, f"async def line_{block.line}() -> None:"
        for number, line in enumerate(block.code.splitlines(), start=block.line - 1):
            lines[number] = line if section == FIRST or line == "" else f"    {line}"
    modules[0].write_text("\n".join(lines))
    python = sys.executable
    # Not `ran()`: what the checker refuses is the message of this test.
    checking = await asyncio.create_subprocess_exec(
        *(
            python,
            "-m",
            "ty",
            "check",
            "--python",
            python,
            "--project",
            PACKAGE,
            "--output-format",
            "concise",
            *modules,
        ),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert (await checking.communicate())[0].decode() == "All checks passed!\n"


# What the README says of its functions


async def test_a_page_opens_only_a_task_of_its_visitor(reader: Reader) -> None:
    site = await reader.read("Show a Task in a web page")
    task_id = await site.start_task("ann", "What do we sell?")
    with pytest.raises(HTTPException) as refused:
        await site.follow_task("bob", task_id)
    assert refused.value.status_code == 404
    page = await site.follow_task("ann", task_id)
    assert page.headers["content-type"] == "text/event-stream"
    blocks = [block async for block in page.body_iterator]
    assert blocks[-2:] == [b'data: "Chairs."\n\n', b'event: done\ndata: {"status": "completed"}\n\n']


async def test_a_batch_loses_nothing_to_one_failure_and_starts_nothing_twice(reader: Reader, agent: Agent) -> None:
    section = "Retry without a second Task"
    await reader.read(section)
    said = reader.said
    assert re.fullmatch(r"1042: Reply 1042\n1043: Reply 1043\n1044: The Task order-1044-late-reply-1 failed.*\n", said)
    tries = ["order-1042-late-reply-1", "order-1043-late-reply-1", "order-1043-late-reply-2", "order-1044-late-reply-1"]
    assert sorted(agent.asked) == ["order-1042-late-reply", *tries]

    # The process stopped, and starts again.
    await reader.run([block for block in BLOCKS if block.section == section][-1])
    assert reader.said == said
    assert sorted(agent.asked) == ["order-1042-late-reply", *tries]


async def test_the_same_refund_under_two_calls_pays_once_and_only_for_the_person_who_asks(reader: Reader) -> None:
    readme = await reader.read("Let a Task call your functions")
    task = await readme.sdk.ask("Refund orders.")
    refunded = "Order 1042 is refunded."
    refused = "Refused: this person did not place this order."
    assert await task.result() == f"{refunded}\n{refunded}\n{refused}\n{refused}"
    assert PAID == ["refund-1042"]


async def test_a_task_that_was_handed_over_stops_when_the_person_leaves(
    reader: Reader, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never_ends(agent: Agent, task: LiveTask, body: Mapping[str, JsonValue]) -> None: ...

    monkeypatch.setitem(SCRIPTS, "Read every contract.", never_ends)
    readme = await reader.read("Let a Task call your functions")
    before = set(agent.tasks)
    work = asyncio.create_task(readme.research("Read every contract."))
    await until(lambda: agent.tasks.keys() - before)
    [task_id] = agent.tasks.keys() - before
    await until(lambda: agent.tasks[task_id].readers == 1)
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert agent.stopped == [task_id]


async def test_the_server_closes_the_client_when_it_stops(reader: Reader) -> None:
    server = await reader.read("Where it runs")
    async with server.lifespan(server.app):
        await server.sdk.ask("What do we sell?")
    with pytest.raises(DualeAIConnectionError):
        await server.sdk.ask("What do we sell?")


# The examples

STOCK: Final = '{"sku": "sku-widget", "available": %s}'
RESERVED: Final = '{"reserved": 5, "left": 115}'
PRICE: Final = '"ValueError: The price is refused: the highest one is 50000 cents"'
PRINTS: Final[dict[str, str]] = {
    "continuation_demo.py": (
        "A robot waved. It smiled. It left.\nThe princess\nA robot waved.\nA princess smiled.\nThey left.\n"
    ),
    "document_upload.py": "One section.\n",
    "inventory_agent.py": (
        f"> How many units of sku-widget are in stock?\n{STOCK % 120}\n{STOCK % 120}\n\n"
        f"> Reserve 5 units of sku-widget for order 42, then say how many are left.\n{RESERVED}\n{RESERVED}\n\n"
        f"> Set the price of sku-gadget to 90000 cents.\n{PRICE}\n{PRICE}\n\n"
    ),
    "library_management.py": (
        "Library ID: agent/stock-desk/library-management/ID\nsynthetic-policy.txt: ready\n"
        "The Library stays until a person who can delete it does so in the Dashboard.\n"
    ),
    "serve_tools/try.py": "user:ana shipped on 18 December\nuser:ben No such order for this account.\n",
    "streaming_minimal.py": "Roses are blue\n[corrected]\nRoses are red.\n",
    "streaming_web_ui_pattern.py": (
        "[waiting] \n[writing] They built\n[writing] They built a desk.\n[complete] They built a desk.\n"
    ),
    "tool_execution.py": f"{STOCK % 12}\n{STOCK % 12}\n",
}


@pytest.mark.parametrize("name", PRINTS)
async def test_each_example_prints_what_its_task_gives(
    tmp_path: Path, platform: Platform, agent: Agent, name: str
) -> None:
    arguments: list[str | Path] = []
    if name == "document_upload.py":
        arguments = [tmp_path / "offer.txt"]
        (tmp_path / "offer.txt").write_text("Four desks.")
    example = PACKAGE / "examples" / name
    # This one needs no account.
    env = None if name == "serve_tools/try.py" else settings(platform)
    printed, log = await ran(sys.executable, "-W", "error", example, *arguments, env=env, agent=agent)
    assert printed == PRINTS[name]
    # An error of a function is whole in the log alone.
    assert ("not-a-real-password" in log) if name == "inventory_agent.py" else (log == "")


async def test_two_hosts_of_the_example_serve_another_process_and_one_answers_after_the_other_stops(
    platform: Platform, agent: Agent
) -> None:
    folder, env = PACKAGE / "examples" / "serve_tools", settings(platform)
    async with running(folder / "host.py", env) as first, running(folder / "host.py", env) as second:
        await until(lambda: first.is_serving and second.is_serving)
        for host in (first, second):
            answered = await ran(sys.executable, "-W", "error", folder / "ask.py", env=env, agent=agent)
            assert answered == ("shipped on 18 December\n", "")
            if host is first:
                first.signal(signal.SIGINT)
                assert await first.ended() == 0


SITE: Final = "follow_task.py"


@dataclass
class Site:
    """The site of the example, as a browser on this computer reaches it."""

    address: str
    browser: aiohttp.ClientSession

    async def ask(self, question: str, **headers: str) -> aiohttp.ClientResponse:
        return await self.browser.post(f"{self.address}/tasks", json={"question": question}, headers=headers)

    async def follow(self, task_id: str) -> tuple[int, list[str]]:
        """Read a Task to its end, without the wait before a new try and the signs of life."""
        async with self.browser.get(f"{self.address}/tasks/{task_id}") as answer:
            blocks = (await answer.text()).split("\n\n")
            return answer.status, [one for one in blocks if one and not one.startswith((":", "retry:"))]


@pytest.fixture
async def site(platform: Platform) -> AsyncIterator[Site]:
    # Not with its last line, which takes a port that this computer can already use.
    serve = (sys.executable, "-m", "uvicorn", "follow_task:app", "--app-dir", PACKAGE / "examples", "--port", "0")
    server = await asyncio.create_subprocess_exec(
        *serve, stderr=asyncio.subprocess.PIPE, env={**os.environ, **settings(platform)}
    )
    assert server.stderr is not None
    address = None
    while address is None:
        line = (await server.stderr.readline()).decode()
        assert line, "the server ended"
        address = re.search(r"http://[\d.]+:\d+", line)
    async with aiohttp.ClientSession(headers={"Host": "localhost"}) as browser:
        yield Site(address[0], browser)
    server.terminate()
    await server.communicate()


async def test_the_site_shows_an_answer_again_when_duale_ai_no_longer_has_it(
    site: Site, platform: Platform, agent: Agent
) -> None:
    async with site.browser.get(site.address) as page:
        assert 'new EventSource("/tasks/" + taskId)' in await page.text()
    asked = await site.ask("What do we sell?")
    assert asked.status == 201
    task_id = await asked.json()
    whole = ['data: "Chairs."', 'event: done\ndata: {"status": "completed"}']
    assert await site.follow(task_id) == (200, whole)
    platform.on("http-bridge", "GET", f"{TASKS}/{task_id}", lambda _: Reply(404, problem(404, "NOT_FOUND", "Gone")))
    # The server saves the answer beside the page, which can come back before.
    async with asyncio.timeout(10):
        while await site.follow(task_id) != (200, whole):  # noqa: ASYNC110 -- another process sets no event
            await asyncio.sleep(0.01)


async def test_the_site_refuses_a_stranger_another_site_and_the_task_of_somebody_else(site: Site, agent: Agent) -> None:
    assert (await site.ask("What do we sell?", Host="example.com")).status == 401
    assert (await site.ask("What do we sell?", **{"Sec-Fetch-Site": "cross-site"})).status == 403
    assert (await site.follow("person-2_3f6c2a1e-8b4d-4c7a-9e15-2d8b0f6a4c93"))[0] == 404
    assert agent.asked == {}


def test_every_example_runs_here() -> None:
    folder = {f"serve_tools/{name}.py" for name in ("tools", "host", "ask")}
    assert {str(one.relative_to(PACKAGE / "examples")) for one in EXAMPLES} == {*PRINTS, SITE, *folder}


@pytest.mark.parametrize("example", [one for one in EXAMPLES if one != SERVED], ids=lambda example: example.name)
def test_an_example_names_the_packages_that_it_imports_and_no_other(example: Path) -> None:
    source = example.read_text()
    header = re.match(r"# /// script\n((?:#.*\n)+?)# ///\n", source)
    assert header is not None
    settings = tomllib.loads(re.sub(r"^# ?", "", header[1], flags=re.MULTILINE))
    package = tomllib.loads((PACKAGE / "pyproject.toml").read_text())["project"]
    assert settings["requires-python"] == package["requires-python"]
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    owners = packages_distributions()
    names = {name.partition(".")[0] for name in imported} - sys.stdlib_module_names - {SERVED.stem}
    assert {Requirement(one).name for one in settings["dependencies"]} == {
        owner for name in names for owner in owners.get(name, [name])
    }
