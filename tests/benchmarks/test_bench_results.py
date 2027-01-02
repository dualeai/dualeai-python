"""CodSpeed benchmarks of a large result: of a Tool, which the SDK writes, and of a Task, which it reads."""

import asyncio
import json
from datetime import timedelta

from pydantic import BaseModel
from pytest_codspeed import BenchmarkFixture

from dualeai._wire import read_wire_model
from dualeai.models.bridge import BridgeTaskCompletedResponse
from dualeai.testing import create_mock_sdk

ROWS = [{"id": index, "name": f"Pièce n° {index}", "price": index / 4, "note": None} for index in range(1_000)]


class Product(BaseModel):
    """A row as a model."""

    id: int
    name: str
    price: float
    note: str | None


PRODUCTS = [Product.model_validate(row) for row in ROWS]


def read_by_the_model(benchmark: BenchmarkFixture, returned: object) -> object:
    """Measure the call alone, up to what the model reads: the function is declared before."""
    sdk = create_mock_sdk()

    @sdk.tool(description="Look up every product.", timeout=timedelta(seconds=30))
    async def lookup() -> object:
        return returned

    with asyncio.Runner() as runner:
        read = benchmark(lambda: runner.run(sdk.call_tool("lookup", {})))
        runner.run(sdk.close())
    return read


class TestLargeResult:
    """Each one holds the event loop of the customer while it is written, or read."""

    def test_rows(self, benchmark: BenchmarkFixture) -> None:
        assert read_by_the_model(benchmark, ROWS) == {"result": ROWS}

    def test_models(self, benchmark: BenchmarkFixture) -> None:
        assert read_by_the_model(benchmark, PRODUCTS) == {"result": ROWS}

    def test_of_a_task(self, benchmark: BenchmarkFixture) -> None:
        end = {
            "type": "task.completed",
            "timestamp": "2026-12-28T00:00:00Z",
            "result": {"completion": None, "validated_data": {"rows": ROWS}},
        }
        text = json.dumps(end)
        read = benchmark(lambda: read_wire_model(BridgeTaskCompletedResponse, text, "task.completed"))
        assert read.result.validated_data == {"rows": ROWS}
