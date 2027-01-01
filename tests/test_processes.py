"""What only a real process shows: its signals, its end, its forks, its log, and the network of its settings."""

import asyncio
import random
import re
import signal
import socket
import string
from collections.abc import Mapping

import pytest
from pydantic import JsonValue

from dualeai.models.bridge import ToolHostHeartbeat, ToolHostHello, ToolHostResult, ToolHostUnregister
from tests.support.agent import PlayedAgent
from tests.support.desk import release
from tests.support.host_process import HostProcess, Work, line_to, running_host
from tests.support.live_task import TASKS, LiveTask, until
from tests.support.platform import Platform, Reply
from tests.support.proxy import running_proxy
from tests.support.tool_calls import Run

TASK = "order-1042"


async def offer(platform: Platform, tool: str, inputs: Mapping[str, JsonValue] | None = None) -> Run:
    """Give one run of a function to the host that serves it."""
    return await platform.tool_calls.offer(tool, inputs or {}, task_id=TASK)


async def ready(host: HostProcess, platform: Platform) -> None:
    """Wait until Duale AI knows its functions, or until it wrote why not."""
    await until(lambda: platform.tool_calls.registered or any("Error" in line for line in host.lines))
    assert platform.tool_calls.registered, host.lines


async def over(run: Run, host: HostProcess) -> Mapping[str, JsonValue]:
    """Wait for how a run ended, and give it. A process that ended answers nothing."""
    await until(lambda: run.results or host.is_over)
    assert run.results, host.lines
    return run.results[0]


def random_text(characters: int) -> str:
    """Give a text that weighs something: the encryption compresses one that repeats itself."""
    return "".join(random.choices(string.ascii_letters + string.digits, k=characters))


class NamesTheProcess(PlayedAgent):
    """Gives, as the result of each Task, the process that answered its call."""

    async def play(self, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        task.complete(str(await self.call(task, "process", {})))


async def test_a_signal_gives_back_an_offer_that_a_busy_event_loop_did_not_take_yet_as_never_started(
    platform: Platform,
) -> None:
    async with running_host(platform, "serve", stop=0.5) as host:
        await ready(host, platform)
        busy = await offer(platform, "compute", {"seconds": 3})
        await until(lambda: "computing 3 s" in host.lines)
        offered, before = await offer(platform, "process"), len(platform.tool_calls.said(ToolHostHeartbeat))
        # What the host says after it proves that it heard the offer.
        platform.tool_calls.links[0].say({"type": "heartbeat_request"})
        await until(lambda: len(platform.tool_calls.said(ToolHostHeartbeat)) > before)
        host.signal(signal.SIGTERM)
        assert await host.ended() == 0, host.lines
        assert busy.results == [release(may_have_acted=True)]
        assert offered.results == [release(may_have_acted=False)]


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
async def test_a_signal_lets_the_calls_end_gives_the_longer_ones_back_and_ends_the_process_without_an_error(
    platform: Platform, number: signal.Signals
) -> None:
    async with running_host(platform, "serve", stop=1.5) as host:
        await ready(host, platform)
        short = await offer(platform, "wait", {"seconds": 1})
        long, held = [await offer(platform, tool, {"seconds": 50}) for tool in ("wait", "hold")]
        await until(lambda: {"waiting 1 s", "waiting 50 s", "holding 50 s"} <= set(host.lines))
        host.signal(number)
        assert (await host.ended(), host.lines[-1]) == (0, "serve_tools() returned"), host.lines
        assert short.results == [{"type": "success", "output": "waited"}]
        assert long.results == held.results == [release(may_have_acted=True)]
        assert any(line.endswith(" INFO Stopping: 3 calls still run, 1.5 s at most.") for line in host.lines)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
async def test_a_second_signal_ends_the_process_at_once(platform: Platform, number: signal.Signals) -> None:
    async with running_host(platform, "serve", stop=60) as host:
        await ready(host, platform)
        await offer(platform, "hold", {"seconds": 50})
        await until(lambda: "holding 50 s" in host.lines)
        host.signal(number)
        await until(lambda: any("Stopping: 1 call still runs, " in line for line in host.lines))
        host.signal(number)
        assert await host.ended() == -number


async def test_a_process_that_only_asks_ends_by_itself_once_its_task_has_ended(platform: Platform) -> None:
    agent = NamesTheProcess(platform)
    async with running_host(platform, "ask") as host:
        assert await host.ended() == 0
        [said] = host.said("order-")
        assert re.fullmatch(r"order-1042: \d+", said)
    # Without `close()`, it did not wait for the answer to a goodbye.
    await until(lambda: platform.connections() == 0)
    assert platform.tool_calls.goodbyes == []
    agent.end()


async def test_a_process_that_reads_nothing_of_its_task_ends_by_itself_once_the_task_has_ended(
    platform: Platform,
) -> None:
    agent = NamesTheProcess(platform)
    async with running_host(platform, "ask, and read nothing") as host:
        assert await host.ended() == 0, host.lines
    [answered] = platform.tool_calls.said(ToolHostResult)
    assert answered.result.type == "success"
    # Nobody read the events, and Duale AI alone said the end.
    assert {one.method for one in platform.received} == {"POST"}
    assert platform.tool_calls.said(ToolHostUnregister) == []
    agent.end()


async def test_a_script_that_is_interrupted_while_a_large_result_waits_takes_its_functions_back(
    platform: Platform,
) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    task = LiveTask(platform, TASK)
    async with running_host(platform, "ask", busy=60, idle=60, receipts=0.1) as host:
        # It waits for the result: Duale AI has the Task, and calls its functions.
        await until(lambda: task.readers)
        platform.tool_calls.lost["heartbeat"] = 2
        run = await offer(platform, "repeat", {"text": "x" * 500_000})
        await until(lambda: "heartbeat" in platform.tool_calls.kinds)
        host.signal(signal.SIGINT)
        assert await host.ended() == -signal.SIGINT, host.lines
    await until(lambda: not platform.tool_calls.links)
    # Another host gets the call now, and not after a silence.
    assert (platform.tool_calls.kinds[-2:], run.results) == (["unregister", "ended"], [])


@pytest.mark.parametrize(("level", "shown"), [(None, r"\d\d:\d\d:\d\d INFO "), ("WARNING", "own: "), ("ERROR", None)])
async def test_the_lines_of_serve_tools_show_without_any_setting_and_go_once_where_the_developer_says(
    platform: Platform, level: str | None, shown: str | None
) -> None:
    async with running_host(platform, "serve", level=level) as host:
        await ready(host, platform)
        assert await over(await offer(platform, "process"), host)
        host.signal(signal.SIGTERM)
        assert await host.ended() == 0
    lines = [] if shown is None else [rf"{shown}Serving \d+ Tools", f'{shown}"process" answered', f"{shown}Stopp"]
    found = [line for line in host.lines if line != "serve_tools() returned"]
    assert len(found) == (0 if shown is None else 4), host.lines
    for start in lines:
        assert any(re.match(start, line) for line in found), found


async def test_the_lines_show_once_too_when_the_developer_sets_the_log_up_after_serve_tools(platform: Platform) -> None:
    async with running_host(platform, "serve") as host:
        await ready(host, platform)
        assert await over(await offer(platform, "set_up_the_log"), host)
        host.signal(signal.SIGTERM)
        assert await host.ended() == 0
    assert [line.split()[0] for line in host.lines[1:]] == ["own:", "own:", "own:", "serve_tools()"], host.lines


async def test_the_lines_of_two_agents_show_once_and_go_on_when_the_first_one_leaves(platform: Platform) -> None:
    async with running_host(platform, "serve two Agents") as host:
        await until(lambda: platform.tool_calls.registered == 2 or host.is_over)
        assert await over(await offer(platform, "leave"), host) == {"type": "success", "output": "left"}
        assert await over(await offer(platform, "process"), host)
        # The line comes with the receipt.
        await until(lambda: any('"process" answered' in line for line in host.lines))
        host.signal(signal.SIGTERM)
        assert await host.ended() == 0, host.lines
    # Without the time of each.
    said = [line.partition(" (")[0][9:] for line in host.lines[:-1]]
    assert [re.sub(r"[\d.]+ (s|Tools)", r"… \1", line) for line in said] == [
        "INFO Serving 1 Tool of Agent invoice-desk from " + socket.gethostname(),
        "INFO Serving … Tools of Agent stock-desk from " + socket.gethostname(),
        'INFO "leave" answered in … s.',
        'INFO "process" answered in … s.',
        "INFO Stopping: no call runs.",
        "INFO Stopped.",
    ], host.lines
    # Left as they were.
    assert host.lines[-1] == "level 0, 0 handlers"


async def test_a_name_server_that_does_not_answer_never_holds_the_end_of_the_process(platform: Platform) -> None:
    async with running_host(platform, "serve without a name server", level="INFO") as host:
        await until(lambda: "looking for the address" in host.lines)
        host.signal(signal.SIGTERM)
        # Long before the lookup.
        assert await host.ended() == 0, host.lines
        assert "serve_tools() returned" in host.lines


async def test_a_log_with_lines_that_wait_never_holds_the_end_of_the_process(platform: Platform) -> None:
    async with running_host(platform, "serve with a log that sends mails") as host:
        await ready(host, platform)
        for one in [await offer(platform, "process") for _ in range(50)]:
            assert await over(one, host)
        host.signal(signal.SIGTERM)
        # Its lines alone need 15 s.
        async with asyncio.timeout(5):
            assert await host.ended() == 0, host.lines


async def test_a_log_that_exits_ends_no_host_and_its_fault_shows(platform: Platform) -> None:
    async with running_host(platform, "serve with a log that exits") as host:
        await ready(host, platform)
        for _ in range(2):
            assert await over(await offer(platform, "process"), host)
        host.signal(signal.SIGTERM)
        assert await host.ended() == 0, host.lines
        assert "SystemExit: The log exits." in host.lines


@pytest.mark.parametrize(("results", "characters"), [(1, 1_000_000), (10, 60_000)])
async def test_results_pass_on_a_slow_line_and_their_host_stays_known(
    platform: Platform, results: int, characters: int
) -> None:
    async with (
        # What leaves in turn takes more than 1 s, and a whole result of 1,000,000 characters more than 4 s: a heartbeat
        # behind it would have no answer in time.
        line_to(platform, bytes_per_second=200_000) as line,
        running_host(
            platform, "serve", env={"DUALEAI_ENDPOINT": line.endpoint}, busy=0.1, dead=1.0, dead_large=4.0
        ) as host,
    ):
        await ready(host, platform)
        # Duale AI can take a moment to store a result: until then, only the answers to the heartbeats come back.
        platform.tool_calls.lost["receipt"] = results
        texts = [random_text(characters) for _ in range(results)]
        runs = [await offer(platform, "repeat", {"text": text}) for text in texts]
        for one, text in zip(runs, texts, strict=True):
            assert await over(one, host) == {"type": "success", "output": text}
        # A line that the host gave up still brings what had left: another call would need another one.
        assert await over(await offer(platform, "process"), host)
        assert platform.tool_calls.opened == 1


async def test_a_line_that_goes_silent_is_left_for_another_one(platform: Platform) -> None:
    async with (
        line_to(platform) as line,
        running_host(
            platform, "serve", env={"DUALEAI_ENDPOINT": line.endpoint}, level="DEBUG", busy=0.3, dead=1.0
        ) as host,
    ):
        await ready(host, platform)
        waits = await offer(platform, "wait", {"seconds": 3})
        await until(lambda: "waiting 3 s" in host.lines)
        line.lose_what_is_open()
        await until(lambda: platform.tool_calls.opened == 2)
        assert await over(waits, host) == {"type": "success", "output": "waited"}
        assert host.lines.count("waiting 3 s") == 1
        assert "own: The connection to Duale AI was cut: no answer to a heartbeat." in host.lines


async def test_a_silent_line_does_not_hold_the_end_of_the_process(platform: Platform) -> None:
    async with (
        line_to(platform) as line,
        # Nothing tells this host that its line is dead.
        running_host(platform, "serve", env={"DUALEAI_ENDPOINT": line.endpoint}, busy=60, idle=60) as host,
    ):
        await ready(host, platform)
        line.lose_what_is_open()
        host.signal(signal.SIGTERM)
        assert await host.ended() == 0, host.lines


async def test_the_connection_passes_through_the_proxy_of_the_settings_and_no_line_says_its_password(
    platform: Platform,
) -> None:
    async with running_proxy() as proxy:
        through = {"HTTPS_PROXY": f"http://desk:word-1137@{proxy.address}"}
        async with running_host(platform, "serve", env=through) as host:
            await ready(host, platform)
            assert await over(await offer(platform, "process"), host)
        assert {head.split()[1] for head in proxy.heads} == {platform.endpoint.removeprefix("https://")}

        proxy.refusal = "407 Proxy Authentication Required"
        async with running_host(platform, "serve", env=through, level="DEBUG") as refused:
            await until(lambda: any(line.endswith(" Trying again.") for line in refused.lines))
        assert any("HTTP 407" in line for line in refused.lines)
        assert "word-1137" not in "\n".join([*host.lines, *refused.lines])

        before = len(proxy.heads)
        async with running_host(platform, "serve", env={**through, "NO_PROXY": "localhost"}) as direct:
            await ready(direct, platform)
        assert len(proxy.heads) == before


async def test_a_process_that_forks_while_a_function_runs_becomes_two_hosts(platform: Platform) -> None:
    agent = NamesTheProcess(platform)
    async with running_host(platform, "serve") as host:
        await ready(host, platform)
        result = await over(await offer(platform, "fork", {"task_id": "order-1043"}), host)
        # The child answers for its own Task, and the parent goes on with its call, on its connection.
        assert f"order-1043: {result['output']}" in host.lines
        assert platform.tool_calls.opened == 2
        assert len({one.process_id for one in platform.tool_calls.said(ToolHostHello)}) == 2
        # A signal ends a child that serves nothing, as if nothing listened, and the parent goes on.
        assert await over(await offer(platform, "end_a_worker"), host) == {
            "type": "success",
            "output": str(-signal.SIGTERM),
        }
        assert await over(await offer(platform, "process"), host)
    agent.end()


async def test_a_fork_while_the_connection_writes_its_log_leaves_a_child_that_works(platform: Platform) -> None:
    agent = NamesTheProcess(platform)
    async with running_host(platform, "fork often") as host:
        assert await host.ended() == 0
    # The parent, then its child, each time.
    said = [line.split(": ") for line in host.said("order-")]
    assert [name for name, _ in said] == [f"order-{who}-{number}" for number in range(3) for who in ("parent", "child")]
    assert len({process for _, process in said}) == 4
    agent.end()


class CallsOften(PlayedAgent):
    """Has a line of the log for each of its calls."""

    async def play(self, task: LiveTask, body: Mapping[str, JsonValue]) -> None:
        await asyncio.gather(*(self.call(task, "process", {}) for _ in range(12)))
        task.complete("done")


@pytest.mark.parametrize(
    ("work", "tasks"),
    [
        ("fork behind the log", 1),
        ("close, then fork behind the log", 1),
        ("fork behind the log of five customers", 5),
    ],
)
async def test_a_fork_while_lines_of_the_log_wait_leaves_a_child_that_writes_its_own(
    platform: Platform, work: Work, tasks: int
) -> None:
    agent = CallsOften(platform)
    async with running_host(platform, work) as host:
        assert await host.ended() == 0, host.lines
    said = sorted(host.said("order-", "the child "))
    assert said == [*(f"order-{one:04}: done" for one in range(tasks)), "the child ended with 0"]
    agent.end()
