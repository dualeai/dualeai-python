# Duale AI Python SDK

[Duale AI](https://duale.ai) lets companies delegate work to AI. With `dualeai`, your async Python application submits
Tasks, and the SDK validates a Task's result against the Pydantic model that you pass as `res`. Your code says what
each Task needs: its objective, its deadline, and its result format. Duale AI chooses each Task's models from your
Tenant's model pool. Python functions that you declare with `@tool` become Tools: your Tasks call them, and they run in
your own process.

## What you can build

- Get a Task's result as a validated Pydantic model:
  [Install the SDK and submit your first Task](https://duale.ai/en/docs/sdk)
- Show a free-text answer while Duale AI writes it: [Streaming answers](https://duale.ai/en/docs/sdk/streaming)
- Follow up on a Task in a new Task that continues its history:
  [Continue a Task](https://duale.ai/en/docs/sdk/concepts#continue-a-task)
- Set each Task's accuracy, cost, and speed preferences:
  [RoutingPolicy](https://duale.ai/en/docs/sdk/reference#routingpolicy)
- Let Tasks call your Python functions: [SDK Tool serving](https://duale.ai/en/docs/sdk/tools)
- Send files with a Task: [Task attachments](https://duale.ai/en/docs/sdk/attachments)
- Keep documents in a Library for your Tasks to search:
  [Library management](https://duale.ai/en/docs/sdk/manage-libraries)
- Test your application offline: [MockSDK](https://duale.ai/en/docs/sdk/reference#mocksdk)
- Reuse the result of an expensive function in your process:
  [Activity caching](https://duale.ai/en/docs/sdk/activity-caching)

The [API reference](https://duale.ai/en/docs/sdk/reference) lists every method.

## Before you begin

Ask your administrator for these before your first live Task:

- A provisioned Tenant: a Tenant separates access, configuration, usage, cost, Tasks, and records
- An Agent Identity API token: your application runs as that Agent Identity, which gives each Task its permissions
- A model pool with at least one model enabled in your Tenant

[Task actions](https://duale.ai/en/docs/sdk/reference#task-actions) lists the permission that your token needs for
each Task operation.

## Install

Use CPython 3.10 through 3.14 on Linux or macOS, and install in a virtual environment:

```bash
python -m pip install dualeai
```

Pin the `dualeai` version that you test with, and read the
[release notes](https://github.com/dualeai/dualeai-python/releases) before you upgrade.

## Run the first live Task

Set your Agent Identity API token:

```bash
export DUALEAI_TOKEN=dualeai_your_provisioned_token_here
```

Set `DUALEAI_ENDPOINT` when your administrator gives you another API origin.

This example runs a live Task. Duale AI bills its time, and your model provider bills its model calls. Save the
example as `quickstart.py`:

```python
import asyncio

from pydantic import BaseModel

from dualeai import ask, create_sdk


class SupportDecision(BaseModel):
    next_action: str
    reason: str


async def main() -> None:
    async with create_sdk() as sdk:
        response = await ask(
            objective=(
                "Synthetic support case: A customer asks to reset an account password, "
                "but identity verification has not been completed. Recommend the next "
                "safe step and explain why; do not change the account."
            ),
            res=SupportDecision,
            sdk=sdk,
        )
        print(response.task_id)
        decision = await response.model()
        print(decision.next_action)


asyncio.run(main())
```

Run `python quickstart.py`. It prints the Task ID, then the proposed next action, for example:

```text
3f6c2a1e-8b4d-4c7a-9e15-2d8b0f6a4c93
verify_identity
```

`ask()` returns an `AgentResponse` handle before the Task ends. `await response.model()` waits until the Task ends and
validates its result against `SupportDecision`. Keep the Task ID: if your process restarts or `model()` raises
`DualeAIConnectionError`, you need it to
[observe the Task outcome](https://duale.ai/en/docs/sdk/concepts#observe-the-task-outcome). If the script raises an
exception, see [SDK troubleshooting](https://duale.ai/en/docs/sdk/troubleshooting) and the
[SDK error reference](https://duale.ai/en/docs/sdk/errors).

For your own Task, follow [Write the Task request](https://duale.ai/en/docs/sdk/concepts#write-the-task-request) for
the objective, and pass `deadline=` to `ask()` to replace the
[default deadline](https://duale.ai/en/docs/agent-harness/limits#plan-around-the-deadline).

## Integrate into your application

- Streaming: show streamed text while the Task runs, then replace it with the value that `await response.model()`
  returns. When Duale AI restarts the answer, clear the text already streamed. See
  [Replace the stream with the final result](https://duale.ai/en/docs/sdk/streaming#replace-the-stream-with-the-final-result).
- Tools: submit Tasks from the SDK instance that publishes your Tools, because Duale AI sends each Task's Tool Calls
  to the instance that submitted it. Make each Tool safe to call again with the same Tool Call: record each change it
  makes, and check that record before you repeat the change. See
  [Handle delivery and retries](https://duale.ai/en/docs/sdk/tools#handle-delivery-and-retries).
- Stopping: to stop a Task, call `await response.stop(reason)`, then wait on `model()` for its outcome. Cancelling
  `response.task` closes your local connection. See [Stop a Task](https://duale.ai/en/docs/sdk/concepts#stop-a-task).

## Configure the SDK

[SDK configuration](https://duale.ai/en/docs/sdk/configuration) lists every setting, the outbound destinations to
allow, and telemetry export.

If your application configures logging, configure it after you create the SDK. Creating the SDK replaces your
process's root logging handlers and its structlog configuration. See
[Logging](https://duale.ai/en/docs/sdk/configuration#logging).

## Project links

- [SDK documentation](https://duale.ai/en/docs/sdk)
- [Examples](https://github.com/dualeai/dualeai-python/tree/main/examples)
- [Release notes](https://github.com/dualeai/dualeai-python/releases)
- [Issues](https://github.com/dualeai/dualeai-python/issues)
- [Support](https://duale.ai/en/legal/contact#contacts): help with your account and Duale AI
- [Contributing](https://github.com/dualeai/dualeai-python/blob/main/CONTRIBUTING.md)
- [Security policy](https://github.com/dualeai/dualeai-python/security/policy): report a suspected vulnerability
  privately
- [Apache-2.0 license](https://github.com/dualeai/dualeai-python/blob/main/LICENSE)
