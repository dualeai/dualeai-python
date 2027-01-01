"""CodSpeed benchmarks of what the SDK costs for each request, each event of a Task and each call of a Tool.

Run them with `make test-bench`. CodSpeed keeps the CPU and memory signals: this file sets no threshold. Each benchmark
checks what its fixed input gives, outside of what is measured.
"""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel
from pytest_codspeed import BenchmarkFixture

from dualeai._wire import read_wire_model
from dualeai.config import Settings
from dualeai.models.bridge import BridgeContentDeltaResponse, BridgeTaskCompletedResponse, BridgeTaskResult
from dualeai.result_schema import result_reader
from dualeai.tool_context import TaskParticipant, ToolContext
from dualeai.tools._contract import HostedTool, compile_tool
from dualeai.tools.serialization import tool_success_output
from tests.support.roots import ROOT

TOKEN = "dualeai_test_token"
CONTENT_DELTA = json.dumps({"type": "content.delta", "delta": "Hello, world!", "generation": 1, "sequence": 0})
TASK_COMPLETED = json.dumps(
    {
        "type": "task.completed",
        "timestamp": "2026-01-01T00:00:00Z",
        "result": {"completion": "The answer is 42.", "validated_data": None},
    }
)


class Line(BaseModel):
    product: str
    quantity: int


class Invoice(BaseModel):
    supplier: str
    lines: list[Line]


INVOICE = Invoice(supplier="Acme", lines=[Line(product=f"part-{index}", quantity=index) for index in range(100)])


def order(product: str, quantity: int, ctx: ToolContext) -> str:
    return f"{quantity} {product} for {ctx.task_id}"


def declared() -> HostedTool:
    return compile_tool(order, name=None, description="Order a product.", timeout=timedelta(seconds=5))


class TestConfigValidation:
    """The options of a client."""

    def test_config_create_minimal(self, benchmark: BenchmarkFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        # The roots of Duale AI, which come with the SDK, in place of those of the platform of the tests.
        monkeypatch.delenv("DUALEAI_TRUSTED_ROOTS_FILE")
        settings = benchmark(lambda: Settings(token=TOKEN, agent_id=..., endpoint=..., trusted_roots_file=...))
        config = settings.read()
        assert (config.token.get_secret_value(), config.roots.file) == (TOKEN, None)

    def test_config_create_full(self, benchmark: BenchmarkFixture, tmp_path: Path) -> None:
        roots = tmp_path / "roots.public.pem"
        roots.write_text(ROOT.public_key)
        settings = benchmark(
            lambda: Settings(
                token=TOKEN, agent_id="invoice-review", endpoint="https://api.example.com", trusted_roots_file=roots
            )
        )
        config = settings.read()
        assert (config.agent_id, config.endpoint, config.roots.file) == (
            "invoice-review",
            "https://api.example.com",
            roots,
        )


class TestModelValidation:
    """The events of a Task: one for each piece of the text."""

    def test_content_delta_from_json(self, benchmark: BenchmarkFixture) -> None:
        event = benchmark(lambda: read_wire_model(BridgeContentDeltaResponse, CONTENT_DELTA, "content.delta"))
        assert event.delta == "Hello, world!"

    def test_task_completed_from_json(self, benchmark: BenchmarkFixture) -> None:
        event = benchmark(lambda: read_wire_model(BridgeTaskCompletedResponse, TASK_COMPLETED, "task.completed"))
        assert event.result.completion == "The answer is 42."


class TestResult:
    """The type that a request asks for, and the result of its Task."""

    def test_schema_of_a_type(self, benchmark: BenchmarkFixture) -> None:
        reader = benchmark(lambda: result_reader(Invoice))
        assert not reader.is_text

    def test_result_of_a_type(self, benchmark: BenchmarkFixture) -> None:
        reader = result_reader(Invoice)
        result = BridgeTaskResult.model_validate({"completion": None, "validated_data": INVOICE.model_dump()})
        assert benchmark(lambda: reader.read(result, "order-1042")) == INVOICE


class TestTool:
    """A function that the model calls: its declaration once, its inputs and its result at each call."""

    def test_declaration(self, benchmark: BenchmarkFixture) -> None:
        assert benchmark(declared).published.tool.name == "order"

    def test_inputs(self, benchmark: BenchmarkFixture) -> None:
        tool = declared()
        ann = TaskParticipant(id="user:ann")
        context = ToolContext(task_id="order-1042", tool_call_id="call-1", timeout=tool.timeout, started_by=ann)
        inputs = benchmark(lambda: tool.arguments({"product": "bolt", "quantity": 3}, context))
        assert inputs == {"product": "bolt", "quantity": 3, "ctx": context}

    def test_result_plain(self, benchmark: BenchmarkFixture) -> None:
        rows = [{"product": f"part-{index}", "quantity": index} for index in range(100)]
        assert benchmark(lambda: tool_success_output(rows)) == {"result": rows}

    def test_result_model(self, benchmark: BenchmarkFixture) -> None:
        assert benchmark(lambda: tool_success_output(INVOICE)) == INVOICE.model_dump()
