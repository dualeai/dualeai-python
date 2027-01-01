"""A process that hosts functions, as a customer runs one: `support/host_process.py` starts it.

Only its waits are shorter.
"""

import asyncio
import json
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from datetime import timedelta
from types import EllipsisType
from unittest.mock import patch

from dualeai.context import TIMING
from dualeai.sdk import DualeAISDK, connected_sdk

LONG = timedelta(minutes=1)
settings = json.loads(os.environ["HOST_SETTINGS"])
waits = {name: timedelta(seconds=seconds) for name, seconds in settings["waits"].items()}
timing = replace(TIMING, host=replace(TIMING.host, **waits))


def sdk_of(agent_id: str | EllipsisType, *, token: str | EllipsisType = ...) -> DualeAISDK:
    """Make the SDK of one Agent."""
    return connected_sdk(
        token=token,
        agent_id=agent_id,
        endpoint=...,
        trusted_roots_file=...,
        max_concurrent_tools=100,
        timing=timing,
    )


sdk = sdk_of(...)


def say(text: str) -> None:
    """Print a line that the test reads now."""
    print(text, flush=True)  # noqa: T201 -- it speaks to the test


async def answer(task_id: str, one: DualeAISDK = sdk) -> None:
    """Delegate a Task whose Agent calls the functions, and print its result."""
    say(f"{task_id}: {await (await one.ask('Work.', task_id=task_id)).result()}")


async def ask_alone() -> None:
    """Delegate a Task, read nothing of it, and wait for all that still runs in this event loop."""
    await sdk.ask("Work.", task_id="order-1042")
    await asyncio.wait(asyncio.all_tasks() - {asyncio.current_task()})


@sdk.tool(description="Keep the event loop busy.", timeout=LONG)
async def compute(seconds: float) -> str:
    say(f"computing {seconds:g} s")
    time.sleep(seconds)  # noqa: ASYNC251 -- the mistake itself
    return "computed"


@sdk.tool(description="Wait.", timeout=LONG)
async def wait(seconds: float) -> str:
    say(f"waiting {seconds:g} s")
    await asyncio.sleep(seconds)
    return "waited"


@sdk.tool(description="Wait in a thread, which nothing can stop.", timeout=LONG)
def hold(seconds: float) -> str:
    say(f"holding {seconds:g} s")
    time.sleep(seconds)
    return "held"


@sdk.tool(description="Give a text back, after a while.", timeout=LONG)
async def repeat(text: str, seconds: float = 0) -> str:
    await asyncio.sleep(seconds)
    return text


@sdk.tool(description="Name the process.", timeout=LONG)
async def process() -> str:
    return str(os.getpid())


@sdk.tool(description="Set the log up late, as a framework that starts after the functions.", timeout=LONG)
async def set_up_the_log() -> None:
    logging.basicConfig(level=logging.INFO, format="own: %(message)s")


@sdk.tool(description="Fork while this call runs.", timeout=LONG)
async def fork(task_id: str) -> str:
    child = os.fork()
    if child == 0:
        # As the worker of a server that forks: it never returns to the code of its parent.
        try:
            asyncio.run(answer(task_id))
        finally:
            os._exit(0)
    await asyncio.to_thread(os.waitpid, child, 0)
    return str(child)


@sdk.tool(description="Fork a worker that serves nothing, and end it with a signal.", timeout=LONG)
async def end_a_worker() -> str:
    child = os.fork()
    if child == 0:
        # Its own: Python forgets one that comes during the fork.
        signal.raise_signal(signal.SIGTERM)
        os._exit(0)
    _, status = await asyncio.to_thread(os.waitpid, child, 0)
    return str(os.waitstatus_to_exitcode(status))


async def serve() -> None:
    await sdk.serve_tools()
    say("serve_tools() returned")


async def serve_two() -> None:
    """Serve two Agents. The first one that serves leaves when a call of the other one asks for it."""
    other = sdk_of("invoice-desk")
    other.tool(name="remind", description="Remind.", timeout=LONG)(process)

    @sdk.tool(description="End the other SDK of this process.", timeout=LONG)
    async def leave() -> str:
        await other.close()
        return "left"

    await asyncio.gather(other.serve_tools(), sdk.serve_tools())
    log = logging.getLogger("dualeai")
    say(f"level {log.level}, {len(log.handlers)} handlers")


def hold_the_name(*_: object, **__: object) -> None:
    """Answer no question, as when the network of a machine goes away."""
    say("looking for the address")
    time.sleep(50)


class Mail(logging.Handler):
    """A handler that returns once its line has left, as the one of Python for a mail does."""

    def emit(self, record: logging.LogRecord) -> None:
        time.sleep(0.3)
        say(record.getMessage())


def exit_beside(_: logging.LogRecord) -> bool:
    """End the thread that writes a line, unless it is the main one."""
    if threading.current_thread() is not threading.main_thread():
        sys.exit("The log exits.")
    return True


def log_to_a_slow_reader(pause: float) -> logging.Handler:
    """Write each line of the log to a pipe that is read in 25 parts, with a pause after each."""
    reader, writer = os.pipe()

    def read_slowly() -> None:
        while os.read(reader, 8192):
            time.sleep(pause)

    threading.Thread(target=read_slowly, daemon=True).start()
    slow = logging.StreamHandler(os.fdopen(writer, "w"))
    slow.setFormatter(logging.Formatter("%(message)200000s"))
    log = logging.getLogger("dualeai")
    log.addHandler(slow)
    log.setLevel(logging.INFO)
    return slow


def fork_often() -> None:
    """Fork just after each Task, while the thread of the connection writes its lines."""
    log_to_a_slow_reader(0.002)
    for number in range(3):
        asyncio.run(answer(f"order-parent-{number}"))
        child = os.fork()
        if child == 0:
            asyncio.run(answer(f"order-child-{number}"))
            os._exit(0)
        os.waitpid(child, 0)


def fork_behind_the_log(*, customers: int, closes: bool) -> None:
    """Fork while many lines still wait. The child writes one of its own."""
    # One line of each of five customers takes longer, together, than a fork waits.
    slow = log_to_a_slow_reader(0.012)
    # Those of `ask()` itself would wait for the others before the fork.
    slow.addFilter(lambda line: not line.getMessage().startswith("Task "))
    sdks = [sdk_of("stock-desk", token=f"{os.environ['DUALEAI_TOKEN']}-{number}") for number in range(customers)]
    for one in sdks:
        one.tool(description="Name the process.", timeout=LONG)(process)

    async def work() -> None:
        await asyncio.gather(*(answer(f"order-{number:04}", one) for number, one in enumerate(sdks)))
        if closes:
            await asyncio.gather(*(one.close() for one in sdks))

    asyncio.run(work())
    child = os.fork()
    if child == 0:
        # It would wait for ever.
        signal.alarm(8)
        logging.getLogger("dualeai").info("The child.")
        os._exit(0)
    _, status = os.waitpid(child, 0)
    say(f"the child ended with {os.waitstatus_to_exitcode(status)}")


if "level" in settings:
    logging.basicConfig(level=settings["level"], format="own: %(message)s")
match settings["work"]:
    case "ask":
        asyncio.run(answer("order-1042"))
    case "ask, and read nothing":
        asyncio.run(ask_alone())
    case "serve":
        asyncio.run(serve())
    case "serve two Agents":
        asyncio.run(serve_two())
    case "serve without a name server":
        with patch("socket.getaddrinfo", hold_the_name):
            asyncio.run(serve())
    case "serve with a log that sends mails":
        logging.getLogger("dualeai").addHandler(Mail())
        logging.getLogger("dualeai").setLevel(logging.INFO)
        asyncio.run(serve())
    case "serve with a log that exits":
        logging.getLogger("dualeai").addFilter(exit_beside)
        logging.getLogger("dualeai").setLevel(logging.DEBUG)
        asyncio.run(serve())
    case "fork often":
        fork_often()
    case "fork behind the log":
        fork_behind_the_log(customers=1, closes=False)
    case "close, then fork behind the log":
        fork_behind_the_log(customers=1, closes=True)
    case "fork behind the log of five customers":
        fork_behind_the_log(customers=5, closes=False)
