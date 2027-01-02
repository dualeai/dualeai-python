"""`to_sse()`: what a page receives, and what it never does."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import replace
from datetime import date, timedelta
from typing import Literal

import pytest
from pydantic import BaseModel

from dualeai import AgentResponse, DualeAISDK, TaskPage
from tests.support.live_task import LiveTask, until
from tests.support.platform import CUT, Platform, Reply, problem
from tests.support.shared import QUICK, sdk_on

TASK = "supplier-1042"
STEPS = replace(QUICK, attempts=2, step=timedelta(milliseconds=5))
TRACE = "0af7651916cd43dd8448eb211c80319c"
REFUSED = Reply(403, problem(403, "AUTHORIZATION_FAILED", "PRIVATE-DETAIL", trace_id=TRACE))


@pytest.fixture
def live(platform: Platform) -> LiveTask:
    return LiveTask(platform, TASK)


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    async with sdk_on(platform, STEPS) as one:
        yield one


@pytest.fixture(autouse=True)
def _whole_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "dualeai")


def done(status: str) -> str:
    return f'event: done\ndata: {{"status": "{status}"}}\n\n'


async def blocks_of(page: TaskPage) -> list[str]:
    """What the page receives, without the comments."""
    return [block.decode() async for block in page.body if not block.startswith(b":")]


async def shows(task: AgentResponse, text: str) -> None:
    """Wait until a connection that opened after the one of the page has read this much: the page has it too."""
    async with aclosing(task.stream_text()) as steps:
        async for step in steps:
            if step == text:
                return


def problems_of(caplog: pytest.LogCaptureFixture) -> list[int]:
    return [record.levelno for record in caplog.records if record.levelno > logging.INFO]


def facts_of(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str | None]]:
    """The Task and the trace beside each problem in the log."""
    records = [vars(record) for record in caplog.records if record.levelno > logging.INFO]
    return [(record["task_id"], record["trace_id"]) for record in records]


async def test_a_page_that_waits_long_gets_comments_so_that_no_proxy_cuts_it(
    platform: Platform, live: LiveTask
) -> None:
    # Most proxies cut an answer that says nothing for as long as one `silence`.
    async with (
        sdk_on(platform, replace(STEPS, silence=timedelta(seconds=6))) as sdk,
        aclosing(sdk.open_task(TASK).to_sse().body) as body,
    ):
        await anext(body)
        live.write("Hel")
        assert await anext(body) == b'data: "Hel"\n\n'
        async with asyncio.timeout(3):
            # A comment, which `EventSource` skips.
            assert [await anext(body) for _ in range(2)] == [b":\n\n"] * 2
        live.complete("Hello.")
        assert await anext(block async for block in body if block != b":\n\n") == b'data: "Hello."\n\n'


async def test_sends_the_whole_text_at_each_step_then_done(sdk: DualeAISDK, live: LiveTask) -> None:
    page = sdk.open_task(TASK).to_sse()
    assert page.status == 200
    body = page.body
    # Some seconds, so that the pages of a whole site do not come back at once, and nobody waits long.
    retry = re.fullmatch(rb"retry: (\d+)\n\n", await anext(body))
    assert retry is not None
    assert 1_000 <= int(retry[1]) <= 10_000
    live.write("Two\nlines, ")
    assert (await anext(body)).decode() == 'data: "Two\\nlines, "\n\n'
    live.write('"quoted" 👩‍💻')
    assert (await anext(body)).decode() == 'data: "Two\\nlines, \\"quoted\\" 👩‍💻"\n\n'
    live.complete('Two\nlines, "quoted" 👩‍💻')
    assert (await anext(body)).decode() == done("completed")
    with pytest.raises(StopAsyncIteration):
        await anext(body)


@pytest.mark.parametrize("pieces", [[], ["Draft"]])
async def test_sends_the_final_text_when_it_differs_from_the_pieces(
    sdk: DualeAISDK, live: LiveTask, pieces: list[str]
) -> None:
    for piece in pieces:
        live.write(piece)
    live.complete("Final.")
    assert (await blocks_of(sdk.open_task(TASK).to_sse()))[-2:] == ['data: "Final."\n\n', done("completed")]


class Offer(BaseModel):
    """A result with a type that JSON does not have."""

    supplier: Literal["Acme"]
    day: date


async def test_sends_the_checked_result_alone_when_a_type_is_given(sdk: DualeAISDK, live: LiveTask) -> None:
    live.write('{"supplier":').complete(None, {"supplier": "Acme", "day": "2026-12-28", "later": 1})
    _, *blocks = await blocks_of(sdk.open_task(TASK, result=Offer).to_sse())
    assert blocks == ['data: {"supplier":"Acme","day":"2026-12-28"}\n\n', done("completed")]


async def test_says_failed_and_nothing_of_the_result_when_it_has_another_type(
    sdk: DualeAISDK, live: LiveTask, caplog: pytest.LogCaptureFixture
) -> None:
    live.complete(None, {"supplier": "PRIVATE-RESULT", "day": "2026-12-28"})
    _, *blocks = await blocks_of(sdk.open_task(TASK, result=Offer).to_sse())
    assert blocks == [done("failed")]
    assert problems_of(caplog) == [logging.WARNING]
    assert "result.supplier" in caplog.text
    assert "PRIVATE-RESULT" not in caplog.text


@pytest.mark.parametrize(
    ("status", "end"),
    [
        (
            "failed",
            {"type": "task.error", "data": problem(429, "BILLING_LIMIT_EXCEEDED", "PRIVATE-DETAIL", trace_id=TRACE)},
        ),
        (
            # A new Task can succeed. This one never will, so the page must not ask again.
            "failed",
            {
                "type": "task.error",
                "data": problem(503, "LLM_PROVIDERS_UNAVAILABLE", "PRIVATE-DETAIL", trace_id=TRACE, retryable=True),
            },
        ),
        ("stopped", {"type": "task.stopped", "cause": "stop_request", "reason": "PRIVATE-REASON"}),
    ],
)
async def test_says_only_the_status_of_a_task_that_failed_or_was_stopped(
    sdk: DualeAISDK, live: LiveTask, caplog: pytest.LogCaptureFixture, status: str, end: dict[str, object]
) -> None:
    live.write("So far").send(end)
    _, *blocks = await blocks_of(sdk.open_task(TASK).to_sse())
    assert blocks[-1] == done(status)
    assert set(blocks[:-1]) <= {'data: "So far"\n\n'}
    assert facts_of(caplog) == ([(TASK, TRACE)] if status == "failed" else [])


@pytest.mark.parametrize("some_text", [True, False])
async def test_says_failed_and_why_only_in_the_log_when_duale_ai_refuses_the_reading(
    sdk: DualeAISDK, live: LiveTask, caplog: pytest.LogCaptureFixture, some_text: bool
) -> None:
    body = sdk.open_task(TASK).to_sse().body
    await anext(body)
    if some_text:
        live.write("So far")
        assert (await anext(body)) == b'data: "So far"\n\n'
        live.instead.append(REFUSED)
        live.lose()
    else:
        live.instead.append(REFUSED)
    assert [block.decode() async for block in body] == [done("failed")]
    assert problems_of(caplog) == [logging.ERROR]
    assert facts_of(caplog) == [(TASK, TRACE)]
    assert "PRIVATE-DETAIL" in caplog.text


async def test_ends_without_done_when_duale_ai_is_lost_so_that_the_browser_comes_back(
    sdk: DualeAISDK, live: LiveTask, caplog: pytest.LogCaptureFixture
) -> None:
    body = sdk.open_task(TASK).to_sse().body
    await anext(body)
    live.write("So far")
    assert await anext(body) == b'data: "So far"\n\n'
    live.instead += [CUT] * 10
    live.lose()
    assert [block async for block in body] == []
    told = [one for one in caplog.records if "asks again by itself" in one.getMessage()]
    assert [(one.levelno, vars(one)["task_id"]) for one in told] == [(logging.WARNING, TASK)]


async def test_answers_200_when_duale_ai_cannot_be_reached_since_a_browser_never_retries_another_status(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    live.instead += [CUT] * 10
    page = sdk.open_task(TASK).to_sse()
    assert page.status == 200
    assert len(await blocks_of(page)) == 1


async def test_ends_without_done_when_the_sdk_closes(
    sdk: DualeAISDK, live: LiveTask, caplog: pytest.LogCaptureFixture
) -> None:
    body = sdk.open_task(TASK).to_sse().body
    await anext(body)
    live.write("So far")
    await anext(body)
    await sdk.close()
    assert [block async for block in body] == []
    late = sdk.open_task(TASK).to_sse()
    assert late.status == 200
    assert len(await blocks_of(late)) == 1
    # A deploy is no incident.
    assert problems_of(caplog) == []


async def test_closes_the_reading_at_once_when_the_page_leaves(sdk: DualeAISDK, live: LiveTask) -> None:
    body = sdk.open_task(TASK).to_sse().body
    live.write("So far")
    await anext(body)
    await anext(body)
    assert live.readers == 1
    await body.aclose()
    await until(lambda: live.readers == 0)


async def test_is_never_stored_held_back_or_read_as_another_type(sdk: DualeAISDK) -> None:
    assert dict(sdk.open_task(TASK).to_sse().headers) == {
        "Content-Type": "text/event-stream",
        # RFC 9111: "no-store" for the caches, "no-transform" for whatever compresses on the way.
        "Cache-Control": "no-store, no-transform",
        # https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering
        "X-Accel-Buffering": "no",
        "X-Content-Type-Options": "nosniff",
    }


async def test_a_page_that_reads_slowly_gets_the_newest_text(sdk: DualeAISDK, live: LiveTask) -> None:
    task = sdk.open_task(TASK)
    async with aclosing(task.to_sse().body) as body:
        await anext(body)
        live.write("One")
        assert await anext(body) == b'data: "One"\n\n'
        live.write(", two").write(", three")
        await shows(task, "One, two, three")
        assert await anext(body) == b'data: "One, two, three"\n\n'


async def test_pieces_that_cross_while_a_page_reads_slowly_still_make_the_whole_text(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    task = sdk.open_task(TASK)
    async with aclosing(task.to_sse().body) as body:
        await anext(body)
        for pieces, text in (
            ({2: "C"}, "C"),
            # After the one that the page has, and not in order.
            ({6: "G", 4: "E"}, "CEG"),
            # Before one that the page has, beside one after them all.
            ({1: "B", 8: "I"}, "BCEGI"),
            ({3: "D"}, "BCDEGI"),
            ({5: "F"}, "BCDEFGI"),
        ):
            for sequence, piece in pieces.items():
                live.send({"type": "content.delta", "delta": piece, "generation": 1, "sequence": sequence})
            await shows(task, text)
            assert (await anext(body)).decode() == f'data: "{text}"\n\n'


async def test_a_page_that_reads_slowly_gets_nothing_of_an_attempt_that_was_given_up(
    sdk: DualeAISDK, live: LiveTask
) -> None:
    def piece(sequence: int, text: str, generation: int) -> None:
        live.send({"type": "content.delta", "delta": text, "generation": generation, "sequence": sequence})

    task = sdk.open_task(TASK)
    async with aclosing(task.to_sse().body) as body:
        await anext(body)
        piece(0, "First", 1)
        assert await anext(body) == b'data: "First"\n\n'
        # The page reads none of this before the new attempt is there.
        piece(1, " try", 1)
        await shows(task, "First try")
        live.send({"type": "content.reset", "generation": 2})
        piece(2, "Second", 2)
        await shows(task, "Second")
        assert await anext(body) == b'data: "Second"\n\n'


async def test_the_end_of_a_task_does_not_wait_for_the_time_between_two_messages(platform: Platform) -> None:
    live = LiveTask(platform, TASK)
    # Longer than this test may take.
    step = timedelta(minutes=1)
    async with (
        sdk_on(platform, replace(QUICK, step=step)) as sdk,
        aclosing(sdk.open_task(TASK).to_sse().body) as body,
        asyncio.timeout(10),
    ):
        await anext(body)
        live.write("So far")
        assert await anext(body) == b'data: "So far"\n\n'
        live.write(", so good").complete("So far, so good.")
        ending = [block.decode() async for block in body if block != b":\n\n"]
        assert ending == ['data: "So far, so good."\n\n', done("completed")]


async def test_a_text_in_many_small_pieces_is_not_sent_whole_for_each_of_them(platform: Platform) -> None:
    live = LiveTask(platform, TASK)
    async with sdk_on(platform, replace(QUICK, step=timedelta(seconds=0.5))) as sdk:
        task = sdk.open_task(TASK)
        reading = asyncio.create_task(blocks_of(task.to_sse()))
        for count in range(1, 61):
            live.write("x")
            await shows(task, "x" * count)
        live.complete("x" * 60)
        blocks = await reading
    assert blocks[-2] == 'data: "' + "x" * 60 + '"\n\n'
    assert len(blocks) < 30
