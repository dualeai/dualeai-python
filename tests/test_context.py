"""One client in several event loops, threads and processes, and the order in which it closes."""

import asyncio
import gc
import subprocess
import sys
import threading
import weakref
from collections.abc import AsyncIterator, Coroutine
from datetime import timedelta
from textwrap import dedent

import pytest

from dualeai import DualeAIConnectionError
from dualeai.models.bridge import ToolHostUnregister
from tests.support.desk import UNITS
from tests.support.live_task import TASKS, LiveTask, settled, until
from tests.support.platform import Platform, Received, Reply
from tests.support.shared import sdk_on

TASK = "order-1042"


async def test_one_client_works_in_one_event_loop_after_the_other_and_leaves_no_connection(platform: Platform) -> None:
    LiveTask(platform, TASK).write("Hel").complete("Hello.")
    sdk = sdk_on(platform)
    loops = []

    async def work() -> str:
        loops.append(weakref.ref(asyncio.get_running_loop()))
        # Nobody closes the client: the end of the loop does.
        return await sdk.open_task(TASK).result()

    for _ in range(3):
        assert await asyncio.to_thread(lambda: asyncio.run(work())) == "Hello."
    await until(lambda: platform.connections() == 0)
    # A web server that calls `asyncio.run()` for each request keeps nothing of them.
    gc.collect()
    assert [loop() for loop in loops] == [None] * 3


async def test_a_function_that_still_runs_ends_with_an_event_loop_that_is_ended_by_hand(
    platform: Platform,
) -> None:
    LiveTask(platform, TASK)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    sdk, here = sdk_on(platform), asyncio.get_running_loop()
    said: list[str] = []

    @sdk.tool(description="Look.", timeout=timedelta(minutes=1))
    async def lookup() -> None:
        said.append("started")
        try:
            await asyncio.sleep(60)
        finally:
            said.append("ended")

    async def serve() -> None:
        await sdk.ask("Work.", task_id=TASK)
        # The platform lives in the event loop of the test.
        asyncio.run_coroutine_threadsafe(platform.tool_calls.offer("lookup", {}, task_id=TASK), here)
        await until(lambda: said)

    def end_by_hand() -> list[str]:
        # The steps of `asyncio.run()`, but for the one that cancels every task.
        loop = asyncio.new_event_loop()
        loop.run_until_complete(serve())
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()
        return list(said)

    assert await asyncio.to_thread(end_by_hand) == ["started", "ended"]
    # Python names the tasks that stayed in that loop: here, and not in the log of a later test.
    gc.collect()


def in_a_loop_closed_by_hand(work: Coroutine[object, object, str]) -> str:
    """What old code does: `asyncio.run()` would call `shutdown_asyncgens()`."""
    loop = asyncio.new_event_loop()
    text = loop.run_until_complete(work)
    loop.close()
    return text


# What stayed in that loop.
@pytest.mark.filterwarnings("ignore:coroutine method 'aclose' of .* was never awaited:RuntimeWarning")
async def test_a_client_closes_although_an_event_loop_was_closed_by_hand(platform: Platform) -> None:
    LiveTask(platform, TASK).complete("Hello.")
    sdk = sdk_on(platform)
    assert await asyncio.to_thread(in_a_loop_closed_by_hand, sdk.open_task(TASK).result()) == "Hello."
    left = platform.connections()
    assert await sdk.open_task(TASK).result() == "Hello."
    await sdk.close()
    # Those of the other loop: nothing can close them any more.
    await until(lambda: platform.connections() <= left)
    # Python says so when it finds them: here, and not in the log of a later test.
    del sdk
    gc.collect()


async def test_one_client_works_in_several_threads_at_the_same_time(platform: Platform) -> None:
    live = LiveTask(platform, TASK)
    sdk = sdk_on(platform)
    threads = [asyncio.to_thread(lambda: asyncio.run(sdk.open_task(TASK).result())) for _ in range(3)]
    waiting = asyncio.gather(*threads)
    await until(lambda: live.readers == 3)
    live.complete("Hello.")
    assert await waiting == ["Hello."] * 3
    await until(lambda: platform.connections() == 0)


async def test_close_ends_the_calls_of_the_other_event_loops_too(platform: Platform) -> None:
    live = LiveTask(platform, TASK)
    sdk = sdk_on(platform)
    elsewhere = asyncio.create_task(settled(asyncio.to_thread(lambda: asyncio.run(sdk.open_task(TASK).result()))))
    await until(lambda: live.readers == 1)
    await sdk.close()
    error = await elsewhere
    assert isinstance(error, DualeAIConnectionError)
    assert "closed" in str(error)
    await until(lambda: platform.connections() == 0)


async def test_close_ends_the_work_for_the_functions_in_the_other_event_loops_too(
    platform: Platform, caplog: pytest.LogCaptureFixture
) -> None:
    live = LiveTask(platform, TASK)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    sdk = sdk_on(platform)
    sdk.tool(name="lookup", description="Look.", timeout=timedelta(seconds=5))(lambda: 3)

    async def work() -> None:
        await settled((await sdk.ask("Work.", task_id=TASK)).result())

    # One that never ends must not hold the end of the tests.
    elsewhere = threading.Thread(target=lambda: asyncio.run(work()), daemon=True)
    elsewhere.start()
    await until(lambda: live.readers == 1)
    await sdk.close()
    await until(lambda: not elsewhere.is_alive())
    assert not caplog.records


async def test_close_lets_a_function_answer_although_another_event_loop_asked_for_the_same_task(
    platform: Platform,
) -> None:
    live = LiveTask(platform, TASK)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    sdk = sdk_on(platform)
    runs, release = threading.Event(), threading.Event()

    @sdk.tool(description="Look.", timeout=timedelta(minutes=1))
    async def lookup() -> str:
        runs.set()
        await until(release.is_set)
        return "3 units"

    async def work() -> None:
        await settled((await sdk.ask("Work.", task_id=TASK)).result())

    def ask_elsewhere() -> None:
        threading.Thread(target=lambda: asyncio.run(work()), daemon=True).start()

    ask_elsewhere()
    await until(lambda: live.readers == 1)
    run = await platform.tool_calls.offer("lookup", {}, task_id=TASK)
    await until(runs.is_set)
    ask_elsewhere()
    await until(lambda: live.readers == 2)
    closing = asyncio.create_task(sdk.close())
    await until(lambda: platform.tool_calls.said(ToolHostUnregister))
    release.set()
    await closing
    assert run.results == [UNITS]
    await until(lambda: platform.connections() == 0)


async def test_a_client_made_at_the_top_of_a_file_works_after_a_fork(platform: Platform) -> None:
    LiveTask(platform, TASK).complete("Hello.")
    script = dedent(
        """
        import asyncio, os, sys
        from dualeai import create_sdk

        sdk = create_sdk(endpoint=sys.argv[1], token=sys.argv[2])

        async def work():
            print(await sdk.open_task("order-1042").result(), flush=True)

        asyncio.run(work())
        child = os.fork()
        asyncio.run(work())
        if child:
            sys.exit(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))
        """
    )
    command = [sys.executable, "-W", "error", "-c", script, platform.endpoint, platform.token]
    ended = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, timeout=20, check=False)
    assert (ended.stdout, ended.stderr, ended.returncode) == ("Hello.\n" * 3, "", 0)


async def test_a_task_that_is_accepted_while_the_client_closes_is_neither_served_nor_read(platform: Platform) -> None:
    for task_id in (TASK, "order-1043"):
        LiveTask(platform, task_id)
    accepts, runs, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def take(request: Received) -> Reply:
        if isinstance(request.body, dict) and request.body["task_id"] == "order-1043":
            await accepts.wait()
        return Reply(202)

    platform.on("http-bridge", "POST", TASKS, take)
    sdk = sdk_on(platform)

    @sdk.tool(description="Look.", timeout=timedelta(minutes=1))
    async def lookup() -> None:
        runs.set()
        await release.wait()

    await sdk.ask("Work.", task_id=TASK)
    await platform.tool_calls.offer("lookup", {}, task_id=TASK)
    await runs.wait()
    asking = asyncio.create_task(sdk.ask("Work.", task_id="order-1043"))
    await until(lambda: len(platform.bodies(TASKS)) == 2)
    closing = asyncio.create_task(sdk.close())
    await until(lambda: platform.tool_calls.said(ToolHostUnregister))
    accepts.set()
    await asking
    release.set()
    await closing
    # The second one leaves at once, and does not come back. The first one leaves after its call.
    assert [one.registration for one in platform.tool_calls.said(ToolHostUnregister)] == [2, 1]
    assert platform.tool_calls.kinds.count("register") == 1
    assert not [one for one in platform.received if one.method == "GET" and one.path.endswith("order-1043")]


async def test_close_first_lets_the_functions_answer_then_ends_the_readings(platform: Platform) -> None:
    live = LiveTask(platform, TASK)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    sdk = sdk_on(platform)
    release, runs = asyncio.Event(), asyncio.Event()

    @sdk.tool(description="Look.", timeout=timedelta(seconds=5))
    async def lookup() -> str:
        runs.set()
        await release.wait()
        return "3 units"

    task = await sdk.ask("Work.", task_id=TASK)
    reading = asyncio.create_task(settled(task.result()))
    await until(lambda: live.readers == 1)
    run = await platform.tool_calls.offer("lookup", {}, task_id=TASK)
    await runs.wait()
    closing = asyncio.create_task(sdk.close())
    await asyncio.sleep(0)
    with pytest.raises(DualeAIConnectionError, match="closed"):
        await sdk.ask("More.")
    assert not reading.done()
    release.set()
    await closing
    assert run.results == [UNITS]
    assert isinstance(await reading, DualeAIConnectionError)
    await until(lambda: platform.connections() == 0)


async def test_whatever_a_call_does_when_the_client_closes_it_ends_with_the_error_of_the_sdk(
    platform: Platform,
) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    sdk = sdk_on(platform)
    # The next calls have their credential, so each goes from one step to the next in few turns of the loop.
    await sdk.ask("Work.", task_id="first-0001")
    calls: list[asyncio.Task[object]] = []
    for number in range(40):
        # One turn apart: the client closes with a call at each step.
        calls.append(asyncio.create_task(sdk.ask("Work.", task_id=f"order-{number:04}")))
        await asyncio.sleep(0)
    await sdk.close()
    ends = [await settled(call) for call in calls]
    assert [end for end in ends if end is not None and not isinstance(end, DualeAIConnectionError)] == []
    assert any(ends)


async def test_a_client_can_be_closed_twice_and_before_its_first_call(platform: Platform) -> None:
    sdk = sdk_on(platform)
    await sdk.close()
    await sdk.close()
    assert not platform.outer


async def test_each_background_work_has_a_name_that_the_tools_of_python_show(platform: Platform) -> None:
    async def silent() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        await asyncio.Event().wait()

    platform.on("http-bridge", "GET", f"{TASKS}/{TASK}", lambda _: silent())
    async with sdk_on(platform) as sdk:
        steps = asyncio.ensure_future(anext(sdk.open_task(TASK).stream_text()))
        await until(lambda: platform.open_streams == 1)
        names = {task.get_name() for task in asyncio.all_tasks()}
        assert "dualeai: reading Task order-1042" in names
        steps.cancel()
