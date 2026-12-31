"""`ask()`, `next()` and `open_task()`: what leaves, in which order, and what is refused before anything leaves."""

import asyncio
import hashlib
import logging
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel

import dualeai
from dualeai import (
    BusinessError,
    DualeAIAuthError,
    DualeAIConnectionError,
    DualeAISDK,
    FileData,
    RoutingPolicy,
)
from dualeai.sdk import connected_sdk
from tests.support.libraries import Libraries
from tests.support.live_task import TASKS, LiveTask, status_path
from tests.support.platform import CUT, EXCHANGE, Platform, Received, Reply, Service, problem, refused
from tests.support.shared import OPENING, QUICK, completed, event, sdk_on

REGISTRATION = "/v1/hpke/agent/registration"
TENANT = "/v1/hpke/tenants/acme-tenant"


@pytest.fixture
async def sdk(platform: Platform) -> AsyncIterator[DualeAISDK]:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    async with sdk_on(platform) as one:
        yield one


def handed_over(platform: Platform) -> list[dict[str, object]]:
    """The requests that hand a Task over, as Duale AI reads them."""
    return [body for body in platform.bodies(TASKS) if isinstance(body, dict)]


def declare(sdk: DualeAISDK) -> None:
    """Declare a function, which the SDK offers before the next Task leaves."""

    @sdk.tool(description="Units in stock.", timeout=timedelta(seconds=1))
    async def read_stock(sku: str) -> int:
        return 3


async def test_every_option_reaches_duale_ai_in_its_own_words(platform: Platform, sdk: DualeAISDK) -> None:
    task = await sdk.ask(
        "Compare the offers.",
        task_id="supplier-order-1042",
        deadline=datetime(2030, 1, 2, 5, 4, 5, 678000, tzinfo=timezone(timedelta(hours=2))),
        priority="fast",
        routing=RoutingPolicy(
            target_accuracy=0.85,
            target_permissiveness=0.1,
            cost_sensitivity=None,
            speed_preference=1,
            required_capabilities=["math"],
            preferred_capabilities=("finance",),
        ),
        result="markdown",
        streaming=True,
    )
    assert task.task_id == "supplier-order-1042"
    assert handed_over(platform) == [
        {
            "type": "create",
            "task_id": "supplier-order-1042",
            "objective": "Compare the offers.",
            "deadline": "2030-01-02T03:04:05.678000Z",
            "priority": "fast",
            "routing_policy": {
                "target_accuracy": 0.85,
                "target_permissiveness": 0.1,
                "cost_sensitivity": None,
                "speed_preference": 1,
                "required_capabilities": ["math"],
                "preferred_capabilities": ["finance"],
            },
            "response_format": "markdown",
            "response_stream": True,
        }
    ]
    assert platform.received[0].identity == "service_account:stock-desk"


async def test_a_request_without_options_leaves_every_choice_to_duale_ai(platform: Platform, sdk: DualeAISDK) -> None:
    tasks = await asyncio.gather(sdk.ask("One."), sdk.ask("Two."))
    assert tasks[0].task_id != tasks[1].task_id
    for task in tasks:
        # What Duale AI accepts as the ID of a Task.
        assert re.fullmatch(r"[A-Za-z0-9_-]{10,128}", task.task_id)
        [body] = [one for one in handed_over(platform) if one["task_id"] == task.task_id]
        assert sorted(body) == ["deadline", "objective", "routing_policy", "task_id", "type"]
        assert body["routing_policy"] == {}


async def test_without_a_deadline_a_task_has_30_minutes_from_when_it_leaves(
    platform: Platform, sdk: DualeAISDK
) -> None:
    offered = datetime.max.replace(tzinfo=UTC)

    async def slow_offer(_: Received) -> Reply:
        nonlocal offered
        await asyncio.sleep(0.1)
        offered = datetime.now(UTC)
        return Reply(202)

    platform.on("http-bridge", "POST", REGISTRATION, slow_offer)
    declare(sdk)
    await sdk.ask("How many units?")
    deadline = datetime.fromisoformat(str(handed_over(platform)[0]["deadline"]))
    assert offered + timedelta(minutes=30) <= deadline <= datetime.now(UTC) + timedelta(minutes=30)


async def test_the_files_come_first_then_the_functions_then_the_task_which_names_the_files(
    platform: Platform, sdk: DualeAISDK
) -> None:
    library_id, document_id = "01935b8a-7fb0-7b6b-93f7-0123456789ab", "376dbee0-d70a-52e4-a801-d9dd72a5a083"
    at, data = "2026-12-27T09:30:00Z", b"12 units"

    def library(request: Received) -> Reply:
        given = request.body if isinstance(request.body, dict) else {}
        times = {"updated_at": at, "created_at": at, "deleted_at": None}
        return Reply(200, {**given, "id": library_id, "tags": {}, "updated_by": "x", **times})

    states = iter(["processing", "processing", "ready"])

    # The Library of this Task holds the file already, as after a first try: `ask()` still waits until it is read.
    def documents(_: Received) -> Reply:
        document = {
            "document_id": document_id,
            "library_id": library_id,
            "filename": "stock.txt",
            "description": None,
            "content_type": "text/plain",
            "size_bytes": 8,
            "page_count": 1,
            "created_at": at,
            "deleted_at": None,
            "progress_pct": None,
            "failure": None,
            "tags": {"sha256": hashlib.sha256(data).hexdigest()},
            "status": next(states),
        }
        return Reply(200, {"documents": [document], "next_cursor": None})

    platform.on("libraries", "POST", TENANT, library)
    platform.on("libraries", "GET", f"{TENANT}/{library_id}/documents", documents)
    platform.on("http-bridge", "POST", REGISTRATION, lambda _: Reply(202))
    declare(sdk)

    file = FileData(data=data, filename="stock.txt", description="Counted today")
    await sdk.ask("How many units?", files=[file], task_id="order-1042")
    paths = [one.path for one in platform.received]
    files = [index for index, one in enumerate(platform.received) if one.service == "libraries"]
    assert max(files) < paths.index(REGISTRATION) < paths.index(TASKS)
    assert platform.bodies(TENANT) == [{"path": "agent/stock-desk/task/order-1042"}]
    assert handed_over(platform)[0]["attachments"] == [
        {"key": document_id, "filename": "stock.txt", "description": "Counted today"}
    ]


async def test_without_a_function_the_sdk_never_reads_the_task_by_itself(platform: Platform, sdk: DualeAISDK) -> None:
    LiveTask(platform, "order-1042")
    await sdk.ask("Work.", task_id="order-1042")
    # Time for a reading, if something starts one.
    await asyncio.sleep(0.1)
    assert [one.method for one in platform.received] == ["POST"]


async def test_ask_returns_once_duale_ai_has_accepted_the_task_and_not_before(
    platform: Platform, sdk: DualeAISDK
) -> None:
    arrived, accepts = asyncio.Event(), asyncio.Event()

    async def slowly(_: Received) -> Reply:
        arrived.set()
        await accepts.wait()
        return Reply(202)

    platform.on("http-bridge", "POST", TASKS, slowly)
    asked = asyncio.create_task(sdk.ask("Say hello."))
    await arrived.wait()
    assert not asked.done()
    accepts.set()
    await asked


async def test_a_request_whose_answer_was_lost_is_sent_again_as_it_was(platform: Platform, sdk: DualeAISDK) -> None:
    answers = iter([CUT, Reply(202)])
    platform.on("http-bridge", "POST", TASKS, lambda _: next(answers))
    task = await sdk.ask("Say hello.")
    first, second = handed_over(platform)
    assert first["task_id"] == task.task_id
    assert second == first


async def test_a_lost_submission_says_how_to_never_start_a_second_task(platform: Platform, sdk: DualeAISDK) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: CUT)
    with pytest.raises(DualeAIConnectionError) as lost:
        await sdk.ask("Say hello.", task_id="order-1042")
    assert str(lost.value).endswith(
        'The Task can be running: to never start a second one, send the same request again with task_id="order-1042".'
    )
    assert lost.value.retryable
    assert lost.value.task_id == "order-1042"

    # Duale AI did not take this one: nothing runs.
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(429, problem(429, "RATE_LIMIT_EXCEEDED", "Slow down.")))
    with pytest.raises(DualeAIConnectionError) as crowded:
        await sdk.ask("Say hello.")
    assert "can be running" not in str(crowded.value)


async def test_a_call_that_is_given_up_says_how_to_go_on(platform: Platform, sdk: DualeAISDK) -> None:
    arrived = asyncio.Event()

    async def never(_: Received) -> Reply:
        arrived.set()
        await asyncio.Event().wait()
        return Reply(202)

    platform.on("http-bridge", "POST", TASKS, never)
    asked = asyncio.create_task(sdk.ask("Say hello.", task_id="order-1042"))
    await arrived.wait()
    asked.cancel()
    with pytest.raises(asyncio.CancelledError) as gone:
        await asked
    assert 'send the same request again with task_id="order-1042"' in gone.value.__notes__[0]

    platform.on("http-bridge", "GET", f"{TASKS}/order-1042", never)
    with pytest.raises(TimeoutError) as late:
        async with asyncio.timeout(0.05):
            await sdk.open_task("order-1042").result()
    assert late.value.__cause__ is not None
    assert late.value.__cause__.__notes__ == ["The Task goes on: sdk.open_task('order-1042') reads it or stops it."]
    assert not platform.bodies(f"{TASKS}/order-1042/stop")


async def test_a_refusal_says_why_and_for_which_task_and_is_not_tried_again(
    platform: Platform, sdk: DualeAISDK
) -> None:
    trace_id = "0af7651916cd43dd8448eb211c80319c"
    errors = [
        {"message": f"Bad {field}", "details": f"Field '{field}' validation failed", "field": f"body.create.{field}"}
        for field in ("objective", "deadline")
    ]
    refusal = problem(422, "VALIDATION_ERROR", "The request is not valid.", errors=errors, trace_id=trace_id)
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(422, refusal))
    with pytest.raises(BusinessError) as wrong:
        await sdk.ask("Say hello.", task_id="order-1042")
    assert (wrong.value.task_id, wrong.value.code) == ("order-1042", "VALIDATION_ERROR")
    assert wrong.value.trace_id == trace_id
    assert "body.create.objective: Bad objective. body.create.deadline: Bad deadline." in str(wrong.value)
    assert len(handed_over(platform)) == 1

    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(403, problem(403, "AUTHORIZATION_FAILED", "No.")))
    with pytest.raises(DualeAIAuthError):
        await sdk.ask("Say hello.")


async def test_two_clients_with_one_token_each_work_for_their_own_agent(platform: Platform) -> None:
    libraries = Libraries(platform)
    platform.on("http-bridge", "POST", REGISTRATION, lambda _: Reply(202))
    platform.on("http-bridge", "POST", re.compile("/tasks$"), lambda _: Reply(202))

    async def work(agent_id: str) -> None:
        async with connected_sdk(
            token=platform.token, agent_id=agent_id, endpoint=platform.endpoint, trusted_roots_file=..., timing=QUICK
        ) as sdk:
            declare(sdk)
            await sdk.ask("Read it.", task_id=f"task-of-{agent_id}", files=[FileData(agent_id.encode(), "order.txt")])

    await asyncio.gather(work("invoice-review"), work("contract-review"))
    tasks = [
        (one.path, one.body["task_id"])
        for one in platform.received
        if one.path.endswith("/tasks") and isinstance(one.body, dict)
    ]
    assert sorted(tasks) == [
        ("/v1/hpke/tenants/acme-tenant/agents/contract-review/tasks", "task-of-contract-review"),
        ("/v1/hpke/tenants/acme-tenant/agents/invoice-review/tasks", "task-of-invoice-review"),
    ]
    offers = [one["agent_id"] for one in platform.bodies(REGISTRATION) if isinstance(one, dict)]
    assert sorted(offers) == ["contract-review", "invoice-review"]
    assert sorted(libraries.paths) == [
        "agent/contract-review/task/task-of-contract-review",
        "agent/invoice-review/task/task-of-invoice-review",
    ]
    assert {one.identity for one in platform.received} == {"service_account:stock-desk"}
    assert platform.outer_count("POST", EXCHANGE) == 1


async def ask_with_a_file(sdk: DualeAISDK) -> object:
    return await sdk.ask("Read it.", task_id="order-1042", files=[FileData(b"Four desks.", "order.txt")])


async def ask_with_a_function(sdk: DualeAISDK) -> object:
    declare(sdk)
    return await sdk.ask("Read it.", task_id="order-1042")


FORBIDDEN = Reply(403, problem(403, "AUTHORIZATION_FAILED", "The caller lacks permission for this request."))


@pytest.mark.parametrize(
    ("service", "method", "path", "work"),
    [
        ("libraries", "POST", TENANT, ask_with_a_file),
        ("http-bridge", "POST", REGISTRATION, ask_with_a_function),
        ("http-bridge", "POST", TASKS, lambda sdk: sdk.ask("Read it.", task_id="order-1042")),
        ("http-bridge", "GET", f"{TASKS}/order-1042", lambda sdk: sdk.open_task("order-1042").result()),
        ("analytics", "GET", status_path("order-1042"), lambda sdk: sdk.open_task("order-1042").status()),
        ("http-bridge", "POST", f"{TASKS}/order-1042/stop", lambda sdk: sdk.open_task("order-1042").stop("Wrong list")),
    ],
    ids=["the folder of its files", "its functions", "the Task", "its events", "its status", "its stop"],
)
async def test_when_the_agent_is_refused_the_error_names_the_setting(
    platform: Platform,
    sdk: DualeAISDK,
    *,
    service: Service,
    method: str,
    path: str,
    work: Callable[[DualeAISDK], Awaitable[object]],
) -> None:
    platform.on(service, method, path, lambda _: FORBIDDEN)
    with pytest.raises(DualeAIAuthError) as wrong:
        await work(sdk)
    for words in ("The caller lacks permission", "DUALEAI_AGENT_ID", "create_sdk(agent_id=…)"):
        assert words in str(wrong.value)
    assert (wrong.value.code, wrong.value.retryable) == ("AUTHORIZATION_FAILED", False)
    assert wrong.value.task_id == "order-1042"


async def test_a_refusal_that_the_agent_does_not_cause_names_no_setting(platform: Platform, sdk: DualeAISDK) -> None:
    platform.on("libraries", "GET", TENANT, lambda _: FORBIDDEN)
    with pytest.raises(DualeAIAuthError) as wrong:
        await sdk.libraries.list()
    ended = problem(401, "AUTHENTICATION_FAILED", "The presented platform token is invalid or expired")
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(401, ended))
    with pytest.raises(DualeAIAuthError, match="token is invalid or expired") as late:
        await sdk.ask("Read it.")
    invalid = problem(422, "VALIDATION_ERROR", "The request is not valid.")
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(422, invalid))
    with pytest.raises(BusinessError) as refusal:
        await sdk.ask("Read it.")
    assert "agent" not in f"{wrong.value} {late.value} {refusal.value}".lower()


async def test_when_the_functions_cannot_be_offered_each_call_raises_for_its_own_task(platform: Platform) -> None:
    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    async with sdk_on(platform, replace(QUICK, attempts=1)) as sdk:
        declare(sdk)
        refusal = refused(401, "AUTHENTICATION_FAILED", "Service token is not valid")
        platform.intercept(lambda one: refusal if one.path == EXCHANGE else None)
        with pytest.raises(DualeAIAuthError) as wrong:
            await sdk.ask("One.", task_id="order-1042")
        assert wrong.value.task_id == "order-1042"
        platform.intercept(lambda _: None)

        platform.on(
            "http-bridge", "POST", REGISTRATION, lambda _: Reply(503, problem(503, "SERVICE_UNAVAILABLE", "Try again."))
        )
        # Both wait for the same offer.
        first, second = await asyncio.gather(
            sdk.ask("One.", task_id="order-1042"), sdk.ask("Two."), return_exceptions=True
        )
        assert isinstance(first, DualeAIConnectionError)
        assert isinstance(second, DualeAIConnectionError)
        assert first.task_id == "order-1042"
        assert second.task_id not in (None, first.task_id)
        assert len(platform.bodies(REGISTRATION)) == 1

        platform.on("http-bridge", "POST", REGISTRATION, lambda _: Reply(202))
        await sdk.ask("Two.", task_id=second.task_id)
        assert [one["task_id"] for one in handed_over(platform)] == [second.task_id]


WRONG_FORMS: list[tuple[dict[str, object], type[Exception], str]] = [
    ({"prioritty": "fast"}, TypeError, "unexpected keyword argument 'prioritty'"),
    ({"routing": {"targetAccuracy": 1}}, TypeError, '"routing" has no "targetAccuracy". It takes target_accuracy,'),
    ({"routing": 0.9}, TypeError, '"routing" takes a RoutingPolicy'),
    ({"deadline": 600}, TypeError, "datetime.now(UTC) + timedelta(minutes=10)"),
    ({"deadline": timedelta(minutes=10)}, TypeError, "datetime.now(UTC) + timedelta(minutes=10)"),
    ({"deadline": datetime(2030, 1, 2)}, ValueError, "datetime.now(UTC) + timedelta(minutes=10)"),  # noqa: DTZ001 -- the fault itself
    ({"files": "2025.pdf"}, TypeError, '"files" takes a list'),
    ({"files": ["2025.pdf"]}, TypeError, "files[0] is not a file"),
    ({"result": "md"}, ValueError, '"result" has no word "md". It takes text, json, markdown,'),
    ({"result": 5}, TypeError, '"result" takes a type'),
]


@pytest.mark.parametrize(("options", "kind", "says"), WRONG_FORMS)
async def test_what_cannot_be_right_is_refused_before_any_request(
    platform: Platform, sdk: DualeAISDK, options: dict[str, object], kind: type[Exception], says: str
) -> None:
    with pytest.raises(kind) as wrong:
        await sdk.ask("x", **options)  # ty: ignore[no-matching-overload] -- the fault itself
    assert says in str(wrong.value)
    assert not platform.outer


WRONG_VALUES: list[tuple[object, dict[str, object], type[Exception], str]] = [
    ({"private": "x"}, {}, TypeError, '"objective" is refused: Input should be a valid string.'),
    ("", {}, ValueError, '"objective" is refused: String should have at least 1 character.'),
    ("private " * 12_501, {}, ValueError, '"objective" is refused: String should have at most 100000 characters.'),
    ("x", {"priority": "private"}, ValueError, "\"priority\" is refused: Input should be 'standard' or 'fast'."),
    ("x", {"routing": {"target_accuracy": 85}}, ValueError, '"routing.target_accuracy" is refused: '),
    ("x", {"routing": {"required_capabilities": "private"}}, TypeError, '"routing.required_capabilities" is refused: '),
    ("x", {"routing": {"required_capabilities": ["private"]}}, ValueError, '"routing.required_capabilities[0]" is'),
    (
        "x",
        {"routing": {"required_capabilities": None}},
        ValueError,
        '"routing.required_capabilities" is refused: explicit null is not allowed; omit the field instead.',
    ),
    ("private\0", {}, ValueError, '"objective" is refused: it cannot hold any of the characters \\u0000.'),
    (None, {}, TypeError, '"objective" is refused: Input should be a valid string.'),
    ("x", {"result": {"type": "number", "multipleOf": 85**18}}, ValueError, "or beyond 9007199254740991"),
    ("x", {"result": {"type": "number", "maximum": math.inf}}, ValueError, "a number that is not finite"),
    ("x", {"streaming": "private"}, TypeError, '"streaming" is refused: Input should be a valid boolean.'),
]


@pytest.mark.parametrize(("objective", "options", "kind", "says"), WRONG_VALUES)
async def test_a_value_that_duale_ai_refuses_is_refused_before_the_files_leave_and_never_quoted(
    platform: Platform,
    sdk: DualeAISDK,
    *,
    objective: object,
    options: dict[str, object],
    kind: type[Exception],
    says: str,
) -> None:
    calls: list[Callable[..., Awaitable[object]]] = [sdk.ask, sdk.open_task("order-1042").next]
    for call in calls:
        with pytest.raises(kind) as wrong:
            await call(objective, files=[FileData(b"12 units", "stock.txt")], **options)
        assert says in str(wrong.value)
        assert "private" not in str(wrong.value)
        assert "85" not in str(wrong.value)
        # What a crash reporter shows beside it.
        assert wrong.value.__context__ is None
    assert not platform.outer


async def test_next_refuses_the_id_of_the_task_that_it_continues(platform: Platform, sdk: DualeAISDK) -> None:
    with pytest.raises(ValueError, match='"task_id" of its own'):
        await sdk.open_task("order-1042").next("Again.", task_id="order-1042")
    assert not platform.outer


@pytest.mark.parametrize("task_id", ["..", "../../agent", "order 1042", "short", "x" * 129, "", "order-1042\n", 1042])
async def test_a_wrong_task_id_is_one_sentence_wherever_it_is_given(
    platform: Platform, sdk: DualeAISDK, task_id: object
) -> None:
    async def opened(**options: object) -> object:
        return sdk.open_task(**options)  # ty: ignore[no-matching-overload] -- the fault itself

    calls: dict[str, tuple[Callable[..., Awaitable[object]], list[str]]] = {
        "ask()": (sdk.ask, ["x"]),
        "next()": (sdk.open_task("order-1042").next, ["x"]),
        "open_task()": (opened, []),
    }
    for name, (call, given) in calls.items():
        with pytest.raises((ValueError, TypeError)) as wrong:
            await call(*given, task_id=task_id)
        assert str(wrong.value) == f'{name} takes a "task_id" of 10 to 128 letters, digits, "_" or "-".'
    assert not platform.outer


class Decision(BaseModel):
    """What `result=` can be."""

    supplier: str
    day: date


async def test_next_continues_the_task_with_the_same_form_of_result_unless_it_gives_another(
    platform: Platform, sdk: DualeAISDK
) -> None:
    first = await sdk.ask("Which supplier?", task_id="order-1042", result=Decision)
    second = await first.next("And for a smaller order?", task_id="order-1042-small")
    third = await second.next("Explain it.", result="markdown", streaming=True)
    await sdk.open_task("order-1042").next("Say it again.")

    asked, same, words, opened = handed_over(platform)
    assert (same["type"], same["parent_task_id"]) == ("continue", "order-1042")
    assert (same["task_id"], same["objective"]) == ("order-1042-small", "And for a smaller order?")
    assert isinstance(asked["response_format"], dict)
    assert same["response_format"] == asked["response_format"]
    assert (words["parent_task_id"], words["task_id"]) == ("order-1042-small", third.task_id)
    assert words["response_format"] == "markdown"
    # A handle that does not know the form of the first Task leaves it to Duale AI, which keeps that form.
    assert "response_format" not in opened

    # The new Task is read with the type that it inherits: as text, this result would be a string.
    data = {"supplier": "Acme", "day": "2026-12-28"}
    platform.on("http-bridge", "GET", f"{TASKS}/order-1042-small", lambda _: [OPENING, completed(1, None, data)])
    assert await second.result() == Decision(supplier="Acme", day=date(2026, 12, 28))


async def test_a_task_that_open_task_opens_calls_no_function(platform: Platform, sdk: DualeAISDK) -> None:
    calls = 0

    @sdk.tool(description="Units in stock.", timeout=timedelta(seconds=1))
    async def read_stock(sku: str) -> int:
        nonlocal calls
        calls += 1
        return calls

    use: dict[str, object] = {
        "type": "tool.use",
        "timestamp": "2026-12-28T00:00:00Z",
        "tool_call_id": "call-a",
        "name": "read_stock",
        "input": {"sku": "sku-1"},
        "deadline_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat(),
    }
    platform.on("http-bridge", "GET", f"{TASKS}/order-1042", lambda _: [OPENING, event(1, use), completed(2, "ok")])
    assert await sdk.open_task("order-1042").result() == "ok"
    await sdk.close()  # It waits for the calls that run.
    assert calls == 0
    assert [(one.method, one.path) for one in platform.received] == [("GET", f"{TASKS}/order-1042")]


async def test_close_ends_what_still_waits_and_every_later_call_and_stops_no_task(platform: Platform) -> None:
    opened = asyncio.Event()

    async def silent() -> AsyncIterator[str]:
        opened.set()
        yield OPENING
        await asyncio.Event().wait()

    platform.on("http-bridge", "POST", TASKS, lambda _: Reply(202))
    platform.on("http-bridge", "GET", f"{TASKS}/order-1042", lambda _: silent())
    async with sdk_on(platform) as sdk:
        task = await sdk.ask("Say hello.", task_id="order-1042")
        waiting = asyncio.create_task(task.result())
        await opened.wait()
        assert not waiting.done()
    calls: list[tuple[Callable[[], Awaitable[object]], str | None]] = [
        (lambda: waiting, "order-1042"),
        (task.result, "order-1042"),
        (lambda: anext(task.stream_text()), "order-1042"),
        (lambda: sdk.ask("Another.", task_id="order-1043"), "order-1043"),
        (lambda: task.next("More.", task_id="order-1044"), "order-1044"),
        (lambda: task.stop("Late"), "order-1042"),
        (sdk.libraries.list, None),
    ]
    for call, task_id in calls:
        with pytest.raises(DualeAIConnectionError, match="closed") as end:
            await call()
        assert (end.value.retryable, end.value.task_id) == (False, task_id)
    assert [(one.method, one.path) for one in platform.received] == [("POST", TASKS), ("GET", f"{TASKS}/order-1042")]


async def test_the_log_says_that_a_task_lives_and_nothing_of_what_it_holds(
    platform: Platform, sdk: DualeAISDK, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "dualeai")
    platform.on("http-bridge", "GET", f"{TASKS}/order-1042", lambda _: [OPENING, completed(1, "a private answer")])
    await (await sdk.ask("A private question.", task_id="order-1042")).result()
    assert [record.getMessage() for record in caplog.records] == [
        "Task order-1042 was accepted.",
        "Task order-1042 ended on 2026-12-28 at 00:00 UTC.",
    ]
    assert {getattr(record, "task_id", None) for record in caplog.records} == {"order-1042"}


def test_a_client_is_made_without_a_token_and_opens_nothing() -> None:
    assert repr(dualeai.create_sdk().open_task("order-1042")) == "sdk.open_task('order-1042')"
