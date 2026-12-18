# Duale AI Python SDK tests

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then create the environment once with
`make install`. [CONTRIBUTING.md](../CONTRIBUTING.md#rules-that-are-not-obvious-and-are-not-negotiable) states the
rules that every test follows.

## Run the tests

| Type | Command | What it runs |
| --- | --- | --- |
| All | `make test` | Static checks, then functional tests |
| Static | `make test-static` | Lockfile check (uv), format and lint (ruff), type checking (ty), dead code (vulture) |
| Unit | `make test-unit` | Tests with mocked dependencies |
| Integration | `make test-int` | Local multi-component tests against loopback servers |
| Functional | `make test-func` | Unit, then integration tests |
| Benchmark | `make test-bench` | CodSpeed performance benchmarks |

`make lint` formats the code and applies automatic lint fixes. If `uv lock --check` fails, run `uv lock` and commit
`uv.lock`. If vulture flags a name that code reaches dynamically, add it to `vulture_whitelist.py` with its reason.

The coverage gate measures the whole package, so a one-file run fails it. Turn the gate off with `--no-cov`:

```bash
uv run pytest tests/test_utils.py --no-cov
```

## Directory layout

```text
tests/
  conftest.py              # Shared fixtures (minimal_mock_sdk, config_factory)
  mocks/                   # Network-boundary mocks (MockHTTPTransport)
  helpers/                 # Event-injection and scripted protected-transport helpers
  fixtures/                # Static test data
  test_*.py                # Unit and integration tests
  benchmarks/              # CodSpeed benchmarks
```

## Write a test

### Unit test

Mark each unit test `@pytest.mark.unit`. To test behavior that goes through the SDK, use the `minimal_mock_sdk`
fixture: it runs the real SDK with a mock HTTP transport.

```python
import pytest

from dualeai import DualeAISDK, ask
from dualeai.models.bridge import BridgeTaskCreateRequest
from tests.mocks.mock_http import require_mock_http_transport


@pytest.mark.unit
async def test_objective_reaches_the_task_request(minimal_mock_sdk: DualeAISDK) -> None:
    await ask(objective="Test", sdk=minimal_mock_sdk)

    [call] = require_mock_http_transport(minimal_mock_sdk).get_requests()
    request = call["request"]
    assert isinstance(request, BridgeTaskCreateRequest)
    assert request.objective == "Test"
```

### Integration test

Mark each integration test `@pytest.mark.integration`, or it runs with `make test-unit`. Start each server that the
test needs inside the suite, such as an `aiohttp_server` fixture or a local object store. Connect to it through a
loopback address, because the suite blocks every other host. The coverage gate applies to `make test-unit`, so also
cover new code with a unit test.

### Benchmark

Put a benchmark in `tests/benchmarks/` and mark it `@pytest.mark.benchmark`.

## Task stream integrity

`hpke-http` authenticates each complete block of a Task's server-sent events before the SDK's parser receives it, as
its [protected response contract](https://github.com/dualeai/hpke-http/blob/main/PROTOCOL.md#protected-response)
states. The parser relies on that authentication for integrity. It validates each event's JSON, schema, and size, and
checks that the event type matches the payload.

The stream tests prove that:

- an altered block fails without a retry
- reading ends at the Task's final event
- a stream interrupted before its closing record resumes after the last delivered event

## Project links

- [Contributing](../CONTRIBUTING.md)
- [Package README](../README.md)
- [Issues](https://github.com/dualeai/dualeai-python/issues)
- [Security policy](https://github.com/dualeai/dualeai-python/security/policy)
