"""Every answer of Duale AI is read by one reader: a wrong one is refused in the same words, whatever was asked."""

import re
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeAlias

import pytest

from dualeai import BusinessError, DualeAIConnectionError, DualeAISDK, FileData, LibraryUploadError
from tests.support.libraries import DOCUMENTS, LIBRARY, ROOT, UPLOADS, Libraries
from tests.support.live_task import LLM_COSTS, TASKS, LiveTask, settled, status_path
from tests.support.platform import EXCHANGE, OuterReply, Platform, Received, Reply
from tests.support.shared import sdk_on

TASK = "order-1042"
DOCUMENT = "0193b1f0-0000-7000-8000-000000000002"
FILE = FileData(b"3 units", "stock.txt")
ANY = re.compile("")
WRONG = {"secretville": "Secretville"}
"""An object without any field that an answer has."""


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    Libraries(platform)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    async with sdk_on(platform) as one:
        yield one


Read: TypeAlias = Callable[[DualeAISDK], Awaitable[object]]
# What the SDK reads, where Duale AI answers, and what the error calls that answer.
READS: list[tuple[Read, str, str | re.Pattern[str], str]] = [
    (lambda sdk: sdk.libraries.create("contracts"), "POST", ROOT, "a Library"),
    (lambda sdk: sdk.libraries.list(), "GET", ANY, "the Libraries"),
    (lambda sdk: sdk.libraries.get(LIBRARY), "GET", ANY, "a Library"),
    (lambda sdk: sdk.libraries.update(LIBRARY, tags={"year": 2026}), "PATCH", ANY, "a Library"),
    (lambda sdk: sdk.libraries.list_documents(LIBRARY), "GET", ANY, "the documents of a Library"),
    (lambda sdk: sdk.libraries.get_document(LIBRARY, DOCUMENT), "GET", ANY, "a document"),
    (lambda sdk: sdk.libraries.wait_for_document(LIBRARY, DOCUMENT), "GET", ANY, "a document"),
    (lambda sdk: sdk.libraries.upload(LIBRARY, [FILE]), "POST", UPLOADS, "where to send a file"),
    (lambda sdk: sdk.libraries.upload(LIBRARY, [FILE]), "POST", DOCUMENTS, "the receipt of a file"),
    (lambda sdk: sdk.ask("Count.", files=[FILE]), "POST", ROOT, "a Library"),
    (lambda sdk: sdk.ask("Count.", files=[FILE]), "GET", DOCUMENTS, "the documents of a Library"),
]


def refused(error: BaseException | None) -> str:
    """Give the text that each wrong answer has. A file adds its name to it."""
    assert isinstance(error, DualeAIConnectionError | LibraryUploadError)
    assert not error.retryable
    text = str(error)
    assert "Duale AI sent an answer that this version of the SDK cannot read: " in text
    assert text.endswith('Update the package "dualeai".')
    assert "Secretville" not in "".join(traceback.format_exception(error))
    return text


@pytest.mark.parametrize(("read", "method", "path", "named"), READS)
async def test_a_wrong_answer_of_the_libraries_is_refused_once_and_named(
    platform: Platform, sdk: DualeAISDK, read: Read, *, method: str, path: str | re.Pattern[str], named: str
) -> None:
    asked: list[Received] = []

    def wrong(request: Received) -> Reply:
        asked.append(request)
        return Reply(200, WRONG)

    platform.on("libraries", method, path, wrong)
    assert f"cannot read: {named}" in refused(await settled(read(sdk)))
    assert len(asked) == 1


async def test_a_wrong_answer_to_stop_is_refused(platform: Platform, sdk: DualeAISDK) -> None:
    platform.on("http-bridge", "POST", ANY, lambda _: Reply(200, WRONG))
    assert "cannot read: the answer to stop()" in refused(await settled(sdk.open_task(TASK).stop("Cancelled.")))


async def test_a_wrong_status_is_refused(platform: Platform, sdk: DualeAISDK) -> None:
    platform.on("analytics", "GET", status_path(TASK), lambda _: Reply(200, WRONG))
    assert "cannot read: the answer to status()" in refused(await settled(sdk.open_task(TASK).status()))


ASKED = {"agent_id": "stock-desk", "task_id": TASK}
NOT_FOUND = {"result": "not_found", "task": ASKED}
WRONG_COSTS: dict[str, dict[str, object]] = {
    "no Task": {"tasks": []},
    "this Task twice": {"tasks": [NOT_FOUND, NOT_FOUND]},
    "another Task": {"tasks": [{"result": "not_found", "task": {**ASKED, "task_id": "Secretville"}}]},
    "the Executors of a Task": {
        "executors": [],
        "combined": {"cost_by_currency": [], "input_tokens": 0, "output_tokens": 0, "models": []},
    },
    "a result of a later version": {"tasks": [{"result": "Secretville", "task": ASKED}]},
    "a wrong amount": {
        "tasks": [
            {
                "result": "found",
                "task": ASKED,
                "cost_by_currency": [{"currency": "USD", "total_cost": -0.62, "categories": []}],
            }
        ]
    },
}


@pytest.mark.parametrize("answer", WRONG_COSTS.values(), ids=WRONG_COSTS)
async def test_an_answer_about_the_cost_that_does_not_give_this_one_task_is_refused(
    platform: Platform, sdk: DualeAISDK, answer: dict[str, object]
) -> None:
    platform.on("analytics", "POST", LLM_COSTS, lambda _: Reply(200, answer))
    assert "cannot read: the answer to llm_cost()" in refused(await settled(sdk.open_task(TASK).llm_cost()))


async def test_a_wrong_event_is_refused(platform: Platform, sdk: DualeAISDK) -> None:
    LiveTask(platform, TASK).send({"type": "task.completed", "result": WRONG})
    assert "task.completed.result.completion" in refused(await settled(sdk.open_task(TASK).result()))


@pytest.mark.parametrize("body", [b'{"psk_id": "Secretville"}', b"<p>Secretville</p>"])
async def test_a_wrong_credential_is_refused(platform: Platform, sdk: DualeAISDK, body: bytes) -> None:
    platform.intercept(lambda one: OuterReply(201, body) if one.path == EXCHANGE else None)
    assert "the credential" in refused(await settled(sdk.ask("Count.")))


async def test_a_refusal_that_cannot_be_read_still_says_its_status(platform: Platform, sdk: DualeAISDK) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(422, WRONG))
    error = await settled(sdk.ask("Count.", task_id=TASK))
    assert isinstance(error, BusinessError)
    assert "HTTP 422" in str(error)
    assert "Secretville" not in str(error)
