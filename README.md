# Duale AI Python SDK

[![CodSpeed](https://img.shields.io/endpoint?url=https://codspeed.io/badge.json)](https://codspeed.io/dualeai/dualeai-python?utm_source=badge)

[Duale AI](https://duale.ai) lets companies delegate work to AI. With `dualeai`, you delegate a Task from Python in one call, and get back a result that is checked against the type you asked for.

A Task is one request, with its own ID, objective, deadline, and result. An Agent of Duale AI does the work:

- **The Agent comes ready to work.** Every Task can search the web, run code, read your documents, split its work, and use what earlier Tasks taught the Agent. A safety check reads each action before it runs, and its result before the Agent does.
- **You name no model.** Say how much accuracy, speed, and cost matter. Duale AI chooses among the models that your administrator enabled, from any maker, and tries another one when a model fails. For each Task, `llm_cost()` estimates what your model providers charge.
- **The work outlives your process.** After a restart, the Task ID is enough to check, read, stop, or continue the Task. For 30 days, a retry with the same ID never starts it twice.
- **Your functions stay where they are.** A Task calls them in your own processes, which keep their keys and need no public address. Each call says who started the Task.
- **Your data is protected with nothing to set.** Requests and results are [encrypted end to end](https://duale.ai/en/docs/security/end-to-end-encryption) between the SDK and Duale AI, on top of HTTPS. What Duale AI stores stays [encrypted in the European Union, or on your servers](https://duale.ai/en/product/security), and trains no model.

**Build:** [Result](#choose-the-form-of-the-result) · [Deadline, priority, and routing](#say-what-matters-for-a-task) · [Live text](#show-the-text-while-it-is-written) · [Web page](#show-a-task-in-a-web-page) · [Files](#send-files) · [Open, continue, or stop a Task](#open-a-task-again) · [Status and LLM cost](#see-the-status-and-the-llm-cost-of-a-task) · [Safe retry](#retry-without-a-second-task) · [Your functions](#let-a-task-call-your-functions) · [Libraries](#keep-documents-in-a-library) · [Tests](#test-without-a-network)

**Operate:** [Errors](#handle-a-failure) · [Configuration](#configure-the-sdk) · [Where it runs](#where-it-runs) · [Versions](#versions) · [Project links](#project-links)

## Before you begin

You need Python 3.11 to 3.15, on Linux or macOS. The [first example](#run-a-first-task) needs no account and no token.

For a live Task, ask your administrator for these. If your company is new to Duale AI, start at [duale.ai](https://duale.ai).

- **An Agent, with its ID.** The Agent holds the permissions of its Tasks, the Tools, and the memory. It has no prompt: each request holds the whole objective. The documentation calls it an Agent Identity, and shows how to [create one](https://duale.ai/en/docs/identity/credentials-and-lifecycle#create-an-agent-identity-without-changing-its-identifier-later).
- **A service token, which signs the SDK in.** Ask for a token of the service account supplied with your Agent: it works with this Agent alone.
- **At least one enabled model**, in your organization's [model pool](https://duale.ai/en/docs/model-routing/plan-deployment). Its provider bills the model calls to your organization's own account.
- **Money in your organization's prepaid wallet**, after the [free minutes of each month](https://duale.ai/en/product/pricing), which count at standard speed. The wallet pays for the time of your Tasks, and for the files that you store above the free amount.

## Install

In a virtual environment:

```bash
python -m pip install dualeai
```

With uv, `uv add dualeai` does the same.

## Run a first Task

Without a token, `create_mock_sdk()` plays the Agent, and gives the answer that you write in it. Save this as `quickstart.py`:

```python
import asyncio

from pydantic import BaseModel

from dualeai.testing import create_mock_sdk


class Decision(BaseModel):
    supplier: str
    reason: str


sdk = create_mock_sdk(lambda task: Decision(supplier="Supplier B", reason="It delivers within 4 weeks."))


async def main() -> None:
    task = await sdk.ask(
        """Recommend one supplier for 500 office chairs that we need in 4 weeks.
        Supplier A: 92 euros for each chair, delivered in 6 weeks.
        Supplier B: 104 euros for each chair, delivered in 2 weeks.""",
        result=Decision,
    )
    print(task.task_id)

    decision = await task.result()
    print(f"{decision.supplier}: {decision.reason}")


asyncio.run(main())
```

Run it with `python quickstart.py`. It prints the Task ID, then the decision:

```text
3f6c2a1e-8b4d-4c7a-9e15-2d8b0f6a4c93
Supplier B: It delivers within 4 weeks.
```

- `ask()` returns when Duale AI has accepted the Task. From then on, your process can end without losing it.
- `result()` waits for the end of the Task, then gives the result, checked against `Decision` and with its type.

Now let your Agent answer. In `quickstart.py`, these two lines replace the import of `create_mock_sdk` and the line that begins with `sdk =`:

```python
from dualeai import create_sdk

sdk = create_sdk()
```

The Task is now live, and costs its time and its model calls:

```bash
export DUALEAI_TOKEN=dualeai_your_token_here
export DUALEAI_AGENT_ID=your-agent-id
python quickstart.py
```

The SDK reads no `.env` file. With uv, `uv run --env-file .env quickstart.py` does.

The other examples use this `sdk`, with the imports and the `Decision` of `quickstart.py`. Put their lines inside `main()`. A notebook runs them as they are, and takes `await main()` in place of `asyncio.run(main())`.

## Choose the form of the result

The option `result` takes any type that pydantic can read: an object, a list, or a single value.

```python
from datetime import date
from decimal import Decimal


class Invoice(BaseModel):
    number: str
    due: date
    total: Decimal


task = await sdk.ask(
    "List the invoices in this message: INV-7, of 1250.50 euros, is due on 15 January 2027. "
    "INV-8, of 90 euros, is due one week later.",
    result=list[Invoice],
)
for invoice in await task.result():
    print(f"{invoice.number}: {invoice.total} euros on {invoice.due:%d %B}")
```

`due` is a real `date`, and `total` a real `Decimal`:

```text
INV-7: 1250.50 euros on 15 January
INV-8: 90 euros on 22 January
```

| `result`                                                                            | What `await task.result()` gives                                                                                                              |
| ----------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| A pydantic model, a dataclass, or a `TypedDict`                                     | The checked value, with its type. Its fields can be dates, `Decimal`, `UUID`, enums, and other types                                          |
| `list[Invoice]`, `dict[str, int]`, `Literal["yes", "no"]`, `Invoice \| None`, `int` | The same                                                                                                                                      |
| A plain JSON Schema, as a `dict` with its `type`                                    | A value that Duale AI checked, typed as `JsonValue`                                                                                           |
| `"markdown"`, `"html"`, `"csv"`, `"json"`, `"xml"`, or `"yaml"`                     | Text in that form                                                                                                                             |
| Nothing, or `"text"`                                                                | Plain text, with hidden characters that [mark it as written by software](https://duale.ai/en/docs/content-marking). The other forms have none |

A type that JSON Schema cannot describe is refused before anything is sent. On Python 3.11, take `TypedDict` from `typing_extensions`. ty, pyright, and mypy 2.2 or later give each result its exact type.

## Say what matters for a Task

```python
from datetime import UTC, datetime, timedelta

from dualeai import RoutingPolicy

task = await sdk.ask(
    "Compare the warranty terms of the three largest makers of office chairs.",
    deadline=datetime.now(UTC) + timedelta(minutes=10),
    priority="fast",
    routing=RoutingPolicy(target_accuracy=0.85, speed_preference=0.5, cost_sensitivity=0.2),
)
```

- **`deadline`** says when the Task must end, as a date with its time zone. The default is 30 minutes, and the time spent waiting to start counts. A time closer than 3 minutes, or later than 30 days, becomes that limit without an error. Near the deadline, the Agent answers from the work done so far, or the Task fails.
- **`priority`** takes `"fast"`, which waits less, at the fast price. The default is `"standard"`.
- **`routing`** says what weighs more in the choice of a model, from 0 to 1. The numbers are [preferences, not percentages](https://duale.ai/en/docs/model-routing/contract-and-limits#set-preferences-inside-the-pool), and each has a default. To name the kind of work, such as `required_capabilities=["legal"]`, see [task capabilities](https://duale.ai/en/docs/model-routing/task-capabilities).

The objective holds 100,000 characters at most. Longer material goes in [`files`](#send-files).

## Show the text while it is written

```python
task = await sdk.ask("Write a short description of a folding desk.", streaming=True)
async for text in task.stream_text():
    print("\033[H\033[J" + text)  # Clears the terminal first
```

Each step gives the whole text so far, so show it in place of the one before. The last step is always the final text, or the loop raises the error of the Task. Only plain text and `"markdown"` stream, with a model that can. Otherwise, only the final text arrives.

## Show a Task in a web page

The browser needs no token and installs nothing. Your server delegates the Task, then passes it on to the page. With FastAPI:

```python
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import StreamingResponse


async def start_task(person_id: str, question: str) -> str:
    task_id = str(uuid4())
    await save_owner(task_id, person_id)
    await sdk.ask(question, task_id=task_id, streaming=True)
    return task_id  # The page can open the Task from now on


async def follow_task(person_id: str, task_id: str) -> StreamingResponse:
    # Duale AI knows your Agent, not your visitors: your server says who owns a Task.
    if not await owns_task(person_id, task_id):
        raise HTTPException(404)
    page = sdk.open_task(task_id).to_sse()
    return StreamingResponse(page.body, page.status, page.headers)
```

`save_owner` and `owns_task` are your own functions. Another framework takes the same three: `page.status`, `page.headers`, and `page.body`, which is an async generator of bytes. Flask cannot send one, so serve this page from an ASGI application beside it.

The page reads the text with `EventSource`. After a reload, it gets the text so far, then the rest. `output` and `showError` are yours:

```js
const events = new EventSource(`/tasks/${taskId}`);
events.onmessage = ({ data }) => {
  output.textContent = JSON.parse(data); // The whole text so far
};
events.addEventListener("done", ({ data }) => {
  events.close();
  if (JSON.parse(data).status !== "completed") showError();
});
events.onerror = () => {
  if (events.readyState === EventSource.CLOSED) showError(); // Your server refused, for example with a 404
};
```

`done` comes last, with only the status: `completed`, `stopped`, or `failed`. To send a checked result, open the Task with its type: `sdk.open_task(task_id, result=Decision)`. The page then gets one message, the whole result as JSON, before `done`.

**Behind your page, a visitor can reach all that the Agent can read**, its earlier Tasks and files included. So use one Agent, with `create_sdk(token=…, agent_id=…)`, [for each end customer](https://duale.ai/en/docs/libraries/design#serve-several-end-customers-from-one-tenant) whose conversations and files must stay apart, or one for all visitors when they tell it nothing private. Build each Task ID on your server, and check who owns a Task before you open it, as the whole site in [`follow_task.py`](https://github.com/dualeai/dualeai-python/blob/main/examples/follow_task.py) does.

## Send files

```python
from pathlib import Path

task = await sdk.ask(
    "Which clauses changed between these two contracts?",
    files=[(Path("2025.pdf"), "Contract in force"), (Path("2026.pdf"), "Proposed contract")],
)
print(await task.result())
```

`ask()` sends the files, waits until Duale AI can read them, then starts the Task. This can take minutes. The Agent reads the name and the description of each file, of 500 characters at most each.

- A `Path` alone works too. For data in memory or an open file, give `FileData(data=…, filename="2026.pdf", description="Proposed contract")`, where `data` is `bytes`, or a file opened with `"rb"`, such as `upload.file` of a FastAPI form.
- Only a `Path` reads the disk, and a `str` is refused. So never make a `Path` from a name that a visitor chose.
- Files travel over HTTPS, and Duale AI stores them encrypted.
- They stay in a [Library](#keep-documents-in-a-library) that later Tasks of the same Agent can read, until someone deletes them.
- When you retry with the same Task ID, a file that arrived is not sent twice: the SDK knows it by the tag `sha256` of its document.

See the [size limit and the kinds of files](https://duale.ai/en/docs/libraries/limits#what-one-file-can-be) that Duale AI reads.

## Open a Task again

The Task ID is enough, in any process that uses the same Agent. Here, an earlier `ask()` had this `task_id`:

```python
task = sdk.open_task("order-1042-supplier", result=Decision)
async with asyncio.timeout(60):
    print(await task.result())
```

| Call                                     | What it does                                                                                                                                                                                                                                                   |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `await task.result()`                    | Waits for the end of the Task and gives its result. `asyncio.timeout()` ends the wait, never the Task                                                                                                                                                          |
| `await task.status()`                    | Gives the status of the Task now, such as `running`. `None` when nothing is recorded                                                                                                                                                                           |
| `await task.llm_cost()`                  | Estimates what your model providers charge for the Task. `None` when nothing is recorded, or when the Task was refused                                                                                                                                         |
| `await task.next("And for 50 chairs?")`  | Starts a new Task that continues this one, even after a failure, unless this one was refused before it started. It takes the options of `ask()`, and by default keeps the `result`, `streaming`, and `routing` of this one, never its `deadline` or `priority` |
| `await task.stop("Wrong supplier list")` | Asks Duale AI to end the Task, for a reason of 500 characters at most. `result()` raises `TaskStoppedError` when it stopped                                                                                                                                    |

Save each result that you need for longer than 30 days. After that, or with a wrong ID, `result()` waits without an error, until `asyncio.timeout()` ends the wait.

## See the status and the LLM cost of a Task

To see the status of a Task without waiting for its end, for example on a page of your own, call `status()`:

```python
async with asyncio.timeout(5):
    outcome = await sdk.open_task("order-1042-supplier").status()
if outcome is None:
    print("Nothing is recorded")  # Just sent, waiting to start, a wrong ID, or more than a year old
elif outcome.status == "failed":
    print(f"Failed: {outcome.error_code}")
else:
    print(outcome.status)  # Such as "running" or "completed"
```

When Duale AI does not answer in time, this raises a `TimeoutError`: make the call again.

The Task is over when its status is `completed`, `failed`, `stopped`, or `outcome_not_recorded`.

`llm_cost()` estimates what your model providers charge for a Task:

```python
async with asyncio.timeout(5):
    cost = await sdk.open_task("order-1042-supplier").llm_cost()
if cost is not None:
    print(cost.by_currency)  # Such as {'USD': Decimal('0.624213')}
```

The amount follows the [prices that your administrator set](https://duale.ai/en/docs/model-routing/plan-deployment#create-a-disabled-evaluation-route) for each model, and is not what Duale AI charges. A model call made before the model has its prices adds nothing. So an empty `by_currency` means that the cost is unknown, not zero.

To act as soon as a Task ends, wait for `result()`: for some seconds after it returned, both calls can still give `None`, and `status()` can say `running`. The amount can then grow while the Agent's memory learns from the Task, usually within minutes. So read it again before you store or invoice it. The reference explains [each status](https://duale.ai/en/docs/sdk/reference#status) and [what the cost covers](https://duale.ai/en/docs/sdk/reference#llm-cost).

## Retry without a second Task

Choose the Task ID yourself, from what the Task is for:

```python
task = await sdk.ask("Draft a reply to the late delivery of order 1042.", task_id="order-1042-late-reply")
```

For 30 days, the same Task ID gives back the first Task and never starts a second one, even when the request has changed. So a new question takes a new ID, and after a crash or a lost connection, send the same request again. While you still write the objective, leave `task_id` out, or yesterday's answer comes back.

A Task ID has 10 to 128 letters, digits, `_`, or `-`. To make one from any other key, take `hashlib.sha256(key.encode()).hexdigest()`.

A failed Task never runs again, so a new try needs a new ID. Put the number of the try in it:

```python
from dualeai import DualeAIConnectionError, TaskFailedError


async def draft_reply(order: str) -> str:
    attempt = 1
    while True:
        try:
            task = await sdk.ask(
                f"Draft a reply to the late delivery of order {order}.", task_id=f"order-{order}-late-reply-{attempt}"
            )
            return await task.result()
        except TaskFailedError as error:
            if not error.retryable or attempt == 3:
                raise
            attempt += 1
        except DualeAIConnectionError as error:
            if not error.retryable:
                raise
            await asyncio.sleep(30)  # The Task can be running: the same ID finds it
```

For many Tasks at once, wait for them together. With `return_exceptions=True`, one failure loses no other result. A `TaskGroup` would end every other wait:

```python
orders = ["1042", "1043", "1044"]
replies = await asyncio.gather(*map(draft_reply, orders), return_exceptions=True)
for order, reply in zip(orders, replies, strict=True):
    print(f"{order}: {reply}")  # A reply, or the error of this order
```

If this code stops in the middle, run it again: it finds the Tasks that it started, and pays for none of them twice.

## Let a Task call your functions

Save your functions as `tools.py`. Each one becomes a Tool, which a Task can call:

```python
from datetime import timedelta
from typing import Annotated

from pydantic import Field

from dualeai import DualeAISDK

STOCK = {"chair-01": 8}


def declare_tools(sdk: DualeAISDK) -> None:
    @sdk.tool(description="Return the units available for one product.", timeout=timedelta(seconds=30))
    def lookup_stock(sku: Annotated[str, Field(description="Product code, such as chair-01")]) -> dict[str, str | int]:
        return {"sku": sku, "available": STOCK.get(sku, 0)}
```

Declare them before you call `ask()`:

```python
from tools import declare_tools

declare_tools(sdk)
task = await sdk.ask("Can we ship 12 units of chair-01 today?")
print(await task.result())
```

The answer says that only 8 units are left.

Your process is now an [SDK Tool Host](https://duale.ai/en/docs/sdk/tools), or host: a running process that provides SDK Tools. With `ask()` alone, it answers only the Tasks that it started, so keep it running until they end. If it stops, start it again, and retry with the same Task ID: the calls wait for about 4 minutes at most.

**Use an Agent that only your tests use.** Every Task of an Agent sees the Tools of all its hosts, so a laptop beside your production would mix test data with real calls.

The SDK checks what the model sends against the types of the parameters before it calls your function.

- **`name`** replaces the name of the function. The model reads another one, made from yours. An objective can still say "Use `lookup_stock`".
- **`description`** says what the function does and when to call it. The model reads it, never the docstring.
- **`timeout`** says how long the Task waits for the answer, the wait for a host included: one hour at most. After it, an `async def` is cancelled. A plain `def` goes on, and still counts among the calls that run at once.

A plain `def` runs in a thread of its own, so it can wait. An `async def` runs in your event loop, so it must never block it. To declare the method of an object, write `sdk.tool(description=…, timeout=…)(shop.count)`.

### Know who asks

Add a parameter `ctx: ToolContext` when the function acts for a person, or changes something. The model neither sees it nor chooses what it holds. Here, `customer_of`, `has_ordered`, and `pay_once` are your own functions, and [Check who asks](https://duale.ai/en/docs/sdk/serve-tools#check-who-asks) shows the first:

```python
from datetime import timedelta

from dualeai import ToolContext


@sdk.tool(description="Refund one order of the person who asks.", timeout=timedelta(seconds=30))
async def refund_order(order_id: str, ctx: ToolContext) -> str:
    customer = await customer_of(ctx)
    if customer is None or not await has_ordered(customer, order_id):
        return "Refused: this person did not place this order."
    await pay_once(f"refund-{order_id}", order_id)
    return f"Order {order_id} is refunded."
```

- **`ctx.started_by.id`** says who started the Task. When your code calls `ask()`, it is the account of your token, `service_account:…`, never the visitor of your website. For a person signed in to Duale AI, it is `user:…`. Your function decides what each may read or change.
- **`ctx.task_id`** names the Task, and leads to the visitor: choose the Task ID, save the visitor under it before you call `ask()` or `next()`, and look it up in the function. This protects your records, not [what the Agent learned](#show-a-task-in-a-web-page) in another visitor's Task.
- **`ctx.remaining_seconds()`** says how long somebody still waits for the answer, to limit a query to your database.

**[Make each change once](https://duale.ai/en/docs/sdk/serve-tools#make-each-change-once).** A call can run twice, such as when its first host crashes, and the model can ask again under another `ctx.tool_call_id`. So the key of a change is its name in your own records, such as `refund-1042`, never this ID alone. For a thing without a name, build the key from the Task ID and what is ordered: another Task then orders again.

### Return a refusal, raise a fault

The function returns text, a value that JSON can hold, a pydantic model, a dataclass, or nothing. For bytes, such as an image, the model reads an error. A result has a [size limit](https://duale.ai/en/docs/tools/limits#return-sdk-tool-results).

- **A refusal is an answer: return it,** such as `"Only 4 units are left."` The model reads it, and your log shows no failure.
- **A fault is an error: raise it.** The model reads the name and the message of the error, so keep secrets out of both. `raise … from error` keeps the real cause for the [log](#configure-the-sdk) alone.
- **For a fault of this host alone,** such as a lost connection to your database, `raise TryAnotherHost("No database")`, imported from `dualeai`, only before the function changes anything. The model reads nothing, and the call goes to another host, or comes back to this one after 5 seconds.

### Serve every Task

`serve_tools()` opens your functions to every Task of the Agent, whoever started it. Several hosts share the calls, and when one stops, another takes its calls. Save this host as `host.py`, beside `tools.py`:

```python
import asyncio

from dualeai import create_sdk
from tools import declare_tools

sdk = create_sdk(max_concurrent_tools=10)
declare_tools(sdk)
asyncio.run(sdk.serve_tools())  # Until SIGTERM or Ctrl+C
```

Run it with `python host.py`. It logs a line with `Serving`, then a line for each call.

- **When it stops,** the host takes no new call, and the functions that run have 8 seconds to finish. So allow at least 15 seconds between the signal and the end of the process: Docker gives 10 by default.
- **When it loses the connection,** it connects again by itself, however long the outage lasts.
- **When `serve_tools()` raises,** let your platform start the process again. A refused token, or a [key of your endpoint](#configure-the-sdk) that the SDK cannot use, makes it raise at each start: set an alert on this error.

[Serve Tools to every Task](https://duale.ai/en/docs/sdk/serve-tools) goes on to production: an account that can only host, your platform, and what to watch.

When your process ends after each request, as on AWS Lambda, put your functions in an [MCP server](https://duale.ai/en/docs/tools/mcp-connections) instead. It is not told who asks, so let it give only what every user may read.

### Hand work over from another agent

An agent that you built with another framework can delegate long work: give it this function as one of its tools. When the person leaves, your framework cancels the function, and the Task stops with it:

```python
async def research(request: str) -> str:
    """Hand over long work, such as research over many documents. It takes minutes."""
    task = await sdk.ask(request)
    try:
        return await task.result()
    except asyncio.CancelledError:
        await task.stop("The person left.")
        raise
```

## Keep documents in a Library

A Library is a collection of documents that the Tasks of your Agent can search. The service account supplied with an Agent uses the Libraries under `agent/<ID of the Agent>/`, and no other. Here, the ID of the Agent is `purchasing`:

```python
from pathlib import Path

library = await sdk.libraries.create("agent/purchasing/contracts")
receipts = await sdk.libraries.upload(library.id, [(Path("2026.pdf"), "Contract with Supplier B")])
for receipt in receipts:
    document = await sdk.libraries.wait_for_document(library.id, receipt.document_id)
    print(document.filename, document.status, document.failure.detail if document.failure else "")
```

`create()` gives back the Library that has this path when there is one. But a file sent again with `upload()` becomes a second document, so after a `LibraryUploadError`, send only those that are not in its `completed_receipts`.

For another path, or to delete documents, which takes the [permission](https://duale.ai/en/docs/sdk/reference#library-actions) `library:delete`, make a second SDK with the token of [another service account](https://duale.ai/en/docs/identity/service-accounts#create-a-service-account).

`sdk.libraries` also has `list()`, `get()`, `update()`, `list_documents()`, `get_document()`, and `delete_document()`. In `update()`, `tags` replaces all the tags, and a new `path` changes who can access the Library. Only a person can delete a whole Library.

## Test without a network

With `create_mock_sdk()`, your function plays the Agent: it returns what the Agent writes, before your type reads it. Save this as `test_supplier.py`, and run `pytest`:

```python
import asyncio

import pytest
from pydantic import BaseModel

from dualeai import DualeAISDK, TaskFailedError
from dualeai.testing import create_mock_sdk


class Decision(BaseModel):
    supplier: str
    reason: str


async def choose_supplier(sdk: DualeAISDK, offers: str) -> str:
    task = await sdk.ask(f"Recommend one supplier:\n{offers}", result=Decision)
    return (await task.result()).supplier


def test_gives_the_supplier_of_the_decision() -> None:
    sdk = create_mock_sdk(lambda task: Decision(supplier="B", reason="It delivers in time."))
    assert asyncio.run(choose_supplier(sdk, "A: 6 weeks\nB: 2 weeks")) == "B"


def test_fails_when_the_wallet_is_empty() -> None:
    sdk = create_mock_sdk(lambda task: task.fail("BILLING_LIMIT_EXCEEDED"))
    with pytest.raises(TaskFailedError, match="BILLING_LIMIT_EXCEEDED"):
        asyncio.run(choose_supplier(sdk, "A: 6 weeks"))
```

To test one Tool, call it without an Agent. This test goes beside your [`tools.py`](#let-a-task-call-your-functions):

```python
import asyncio

from dualeai.testing import create_mock_sdk
from tools import declare_tools


def test_gives_the_units_of_a_product() -> None:
    sdk = create_mock_sdk()
    declare_tools(sdk)
    stock = asyncio.run(sdk.call_tool("lookup_stock", {"sku": "chair-01"}))
    assert stock == {"sku": "chair-01", "available": 8}
```

`call_tool()` gives what the model reads: text, an object, or `{"result": …}` around another value, such as a list. When your function fails, it raises a `RuntimeError` with the text that the model reads.

To test [who asks](#know-who-asks), save a visitor as your website does. This test goes in the same file, with `refund_order` in `declare_tools()` too:

```python
from dualeai import TaskParticipant


def test_refunds_the_order_of_the_visitor() -> None:
    sdk = create_mock_sdk()
    declare_tools(sdk)
    asyncio.run(save_owner("visit-1042", "ana"))
    website = TaskParticipant(id="service_account:web-shop")
    call = sdk.call_tool("refund_order", {"order_id": "1042"}, task_id="visit-1042", started_by=website)
    assert asyncio.run(call) == "Order 1042 is refunded."
```

Without these options, the Task has a new ID, and `service_account:mock-account` started it.

Your Tools and your type's check really run. The function that plays the Agent can [call your Tools, write live text, or lose the connection](https://duale.ai/en/docs/sdk/reference#test-without-a-network).

In the mock, `status()` and `llm_cost()` change at once. Test the other answers too: `None`, with an ID that no request used, and `running`, read before your function returns. To give a Task a cost, the function calls `task.add_llm_cost("USD", Decimal("0.42"))`.

So that no test starts a live Task, write `os.environ.pop("DUALEAI_TOKEN", None)` in `conftest.py`.

## Handle a failure

When the connection drops, or too many requests leave at once, the SDK waits and tries again, within these [limits](https://duale.ai/en/docs/sdk/limits#watch-a-task-and-recover-from-failures). A failed Task raises only in `result()` and `stream_text()`.

Each error of Duale AI is a `DualeAIError`, with these fields:

- `code`: Duale AI's word for the failure
- `retryable`: `True` when a later try can succeed. For a `TaskFailedError`, that try needs a new Task ID
- `task_id`: the Task, when there is one
- `trace_id`: what our [support](https://duale.ai/en/legal/contact#contacts) needs to find the failure
- `problem_details`: the answer of Duale AI behind the error, when there is one

| Error                    | What happened                                                                                                                                  | What to do                                                                                                                                                                                       |
| ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `TaskFailedError`        | The Task failed, and `code` says why, such as `BILLING_LIMIT_EXCEEDED` when the wallet was empty before the start                              | Use a new Task ID, or `next()` if it had started. Reload an empty wallet first                                                                                                                   |
| `TaskStoppedError`       | Someone stopped the Task: `cause` is `stop_request`. Or the wallet ran out during the work: `cause` is `wallet_empty`                          | Continue the work with `next()`. After `wallet_empty`, reload the wallet first                                                                                                                   |
| `ResultValidationError`  | The result does not match your type                                                                                                            | Read where in `issues`, and the result itself in `result`                                                                                                                                        |
| `LibraryUploadError`     | A file could not be opened, sent, or read. No Task started                                                                                     | When `retryable`, send the same `ask()` again, with `error.task_id`. Otherwise, correct what the message names                                                                                   |
| `BusinessError`          | Duale AI refused the request                                                                                                                   | Correct the fields that `problem_details.errors` names. For `NOT_FOUND`, check the ID                                                                                                            |
| `DualeAIAuthError`       | The token or a permission is refused                                                                                                           | Check that `DUALEAI_AGENT_ID` names your Agent. Then ask your administrator for a new token, or for a service account with the [permission](https://duale.ai/en/docs/sdk/reference#task-actions) |
| `DualeAIConnectionError` | No usable answer came. The Task can still be running                                                                                           | Make the same call again, with `error.task_id` for `ask()` and `next()`. When not `retryable`, first correct what the message names, such as the clock of the machine                            |
| `ConfigurationError`     | A setting is missing or refused, such as the token. Or the SDK cannot use the key of your endpoint. Or your process cannot serve its functions | Do what the message names: correct a setting, install another version, or replace the token. The SDK never retries this error                                                                    |

A wrong option or value that the SDK can check raises a `TypeError` or a `ValueError` before anything is sent. Duale AI checks the rest, and refuses it with a `BusinessError`. The [error reference](https://duale.ai/en/docs/sdk/errors#task-outcomes) explains each code.

## Configure the SDK

| Option of `create_sdk()` | Environment variable         | Default                                                                                                                                               |
| ------------------------ | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `token`                  | `DUALEAI_TOKEN`              | None: the SDK needs one                                                                                                                               |
| `agent_id`               | `DUALEAI_AGENT_ID`           | The ID of the token's service account, right only for the one supplied with an Agent                                                                  |
| `endpoint`               | `DUALEAI_ENDPOINT`           | Duale AI's own address. Set it when your administrator gives you another one                                                                          |
| `trusted_roots_file`     | `DUALEAI_TRUSTED_ROOTS_FILE` | Duale AI's own roots. When Duale AI runs in your own infrastructure, set it to the path of the root public key file that your administrator gives you |
| `max_concurrent_tools`   |                              | 100 calls of your functions at once. Lower it to what your database can take                                                                          |

- The first call, not `create_sdk()`, reads the environment and connects, so an import needs no token.
- An explicit `token=None` or `agent_id=None` is refused at the first call. So when each of your customers has a token, a missing one never falls back to yours.
- `trusted_roots_file` replaces Duale AI's own roots, so the SDK then works only with the deployment in your own infrastructure that the file comes from. Set `endpoint` to its address too: otherwise the first call is refused, so that your token never goes to Duale AI's own address. `create_sdk()` reads the file at once, and `DUALEAI_TRUSTED_ROOTS_FILE` at the first call.
- When none of the roots that the SDK trusts signed the key that your endpoint gives, the call raises a `ConfigurationError` before your request leaves, and the SDK never retries it. Its message lists the fingerprints (`sha256:…`) of these roots: compare them with those that the administrator of the deployment gives you with the file. If something on the way, such as a proxy, replaced the key, it might have seen your service token: [replace the token](https://duale.ai/en/docs/identity/service-accounts#revoke-a-token-or-contain-a-leak). [Connect to Duale AI in your own infrastructure](https://duale.ai/en/docs/sdk/configuration#connect-to-duale-ai-in-your-own-infrastructure) says what the file holds.
- One SDK works for one Agent, in your whole process: make it at the top of a module. For several, make an SDK for each. They can share a token whose service account has the permissions on all of them.
- To replace a token without an interruption, [issue the new one before you revoke the old one](https://duale.ai/en/docs/identity/service-accounts#rotate-a-token-without-an-interruption).
- Your process opens every connection, to these [destinations](https://duale.ai/en/docs/sdk/configuration#allow-outbound-destinations).
- Behind a company proxy, the SDK follows `HTTPS_PROXY` and `NO_PROXY`. When the proxy inspects TLS, [trust its certificate with `SSL_CERT_FILE`, and let the WebSocket connection pass](https://duale.ai/en/docs/sdk/configuration#allow-outbound-destinations).
- The SDK writes to the logger `dualeai` of Python's own `logging`. Warnings and errors show with nothing to set, and so does `INFO` while `serve_tools()` runs. `INFO` adds the start and the end of each Task, and each answer of your functions. [Logging](https://duale.ai/en/docs/sdk/configuration#logging) shows how to print the Task ID of each line.
- Without `serve_tools()`, close the SDK before a process with functions stops, with `await sdk.close()` or the end of `async with sdk:`. Functions that still run get 20 seconds to finish, so allow at least 25, more than Docker's default.

## Where it runs

**In a web server,** close the SDK when the server stops. With FastAPI:

```python
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
    async with sdk:
        yield


app = FastAPI(lifespan=lifespan)
```

An open page holds Uvicorn until its Task ends, so give Uvicorn a limit, such as `--timeout-graceful-shutdown 5`.

**Without `async`,** such as in a script, Flask, or Celery, give one `asyncio.run()` a whole piece of work:

```python
async def decide(offers: str) -> Decision:
    task = await sdk.ask(f"Recommend one supplier:\n{offers}", result=Decision)
    return await task.result()


decision = asyncio.run(decide("A: 6 weeks\nB: 2 weeks"))
```

Never give one to `ask()` and another one to `result()`: when the first ends, nothing answers the calls of your functions any more.

**When uv builds your image,** add `--compile-bytecode` to `uv sync`, as [uv advises](https://docs.astral.sh/uv/guides/integration/docker/#compiling-bytecode). Otherwise, each new container compiles the packages again, and its first `import dualeai` takes about twice as long. `pip` compiles them by itself.

**When your process ends after each request,** as on AWS Lambda, wait for `ask()` before you answer. With files, call it in a background job, such as a queue. To get the result later, call `status()` from a scheduled job, then `result()` after the Task is over. Your functions go in an [MCP server](#serve-every-task).

## Versions

Pin the version that you test with. Before 1.0, a minor version can break your code, and the [release notes](https://github.com/dualeai/dualeai-python/releases) say what to change. Only the latest version gets security fixes.

The public part is what `dualeai` and `dualeai.testing` export and this page shows. The rest can change at any time.

To give a coding assistant this page, for your version, add a line to your `AGENTS.md`:

```markdown
Before you write code with `dualeai`, read what this prints:
`python -c "from importlib.metadata import metadata; print(metadata('dualeai')['Description'])"`
```

## Project links

- [Examples](https://github.com/dualeai/dualeai-python/tree/main/examples): the main uses of the SDK, ready to run
- [Documentation](https://duale.ai/en/docs/sdk)
- [Data protection](https://duale.ai/en/docs/security/data-protection): where your data goes, and what is kept
- [JavaScript and TypeScript SDK](https://github.com/dualeai/dualeai-javascript)
- [Issues](https://github.com/dualeai/dualeai-python/issues)
- [Support](https://duale.ai/en/legal/contact#contacts)
- [Contributing](https://github.com/dualeai/dualeai-python/blob/main/CONTRIBUTING.md)
- [Security policy](https://github.com/dualeai/dualeai-python/security/policy): report a vulnerability privately
- [Apache-2.0 license](https://github.com/dualeai/dualeai-python/blob/main/LICENSE)
