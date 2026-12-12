"""Unit tests for OpenAIProvider (Responses API), pricing, SQL retry, and RCA continuity."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from datapulse_agents.llm import build_llm_provider
from datapulse_agents.llm.openai import OpenAIProvider
from datapulse_agents.llm.pricing import Pricing
from datapulse_agents.rca import (
    RCAContext,
    RCAIncident,
    RCASignal,
    RCAState,
    build_rca_graph,
)
from datapulse_agents.rca.prompts import SUBMIT_HYPOTHESIS_TOOL
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.sql import SUBMIT_SQL_TOOL, CatalogColumn, CatalogTable, SqlAgent
from datapulse_agents.tools import untrusted_tool_result
from datapulse_agents.tools.models import (
    GetLineageOutput,
    LineageEdgeOutput,
    LineageNodeOutput,
    RunSqlInput,
    RunSqlOutput,
)
from datapulse_core.db.tables import Incident
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError, InvalidInputError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMMessage, LLMRequest, ToolCall, ToolSpec
from datapulse_core.settings import Settings

pytestmark = pytest.mark.unit
CASSETTES = Path(__file__).resolve().parents[4] / "tests" / "cassettes"
FAKE_OPENAI_KEY = "sk-synthetic-test-key-never-leak"


def _settings(**overrides: object) -> Settings:
    return Settings.model_validate(
        {
            "db_url": "postgresql://api@localhost/datapulse",
            "db_pipeline_url": "postgresql://pipeline@localhost/datapulse",
            "db_agent_url": "postgresql://agent@localhost/datapulse",
            "db_executor_url": "postgresql://executor@localhost/datapulse",
            "redis_url": "redis://localhost:6379/0",
            "jwt_secret": "fixture-value",
            "llm_cassette_dir": CASSETTES,
            **overrides,
        }
    )


def test_settings_keeps_claude_default_and_validates_openai_key_by_mode() -> None:
    default = _settings()
    assert default.llm_provider == "anthropic"
    assert default.llm_model_reasoning == "claude-sonnet-5-5"
    assert default.llm_model_fast == "claude-haiku-5-5"

    # Replay works with OpenAI selected and no credentials.
    replay = _settings(llm_provider="openai", llm_mode="replay", OPENAI_API_KEY=None)
    assert replay.llm_provider == "openai"

    for mode in ("live", "record"):
        with pytest.raises(ValidationError, match="OPENAI_API_KEY"):
            _settings(llm_provider="openai", llm_mode=mode, OPENAI_API_KEY=None)

    live = _settings(
        llm_provider="openai",
        llm_mode="live",
        OPENAI_API_KEY=FAKE_OPENAI_KEY,
        llm_model_fast="gpt-5-mini",
        llm_model_reasoning="gpt-5",
    )
    provider = build_llm_provider(live)
    assert isinstance(provider, OpenAIProvider)


def test_openai_cached_tokens_counted_once_and_unpriced_model_raises() -> None:
    captured: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url == httpx.URL("https://api.openai.com/v1/responses")
        assert req.headers["authorization"] == f"Bearer {FAKE_OPENAI_KEY}"
        captured.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "model": "gpt-5",
                "status": "completed",
                "output": [
                    {
                        "type": "reasoning",
                        "id": "rs_1",
                        "encrypted_content": "enc_abc123",
                        "summary": [],
                    },
                    {
                        "type": "message",
                        "id": "msg_1",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "ready"}],
                    },
                ],
                "usage": {
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "input_tokens_details": {"cached_tokens": 400},
                },
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAIProvider(SecretStr(FAKE_OPENAI_KEY), Pricing.load(), client=client)

    response = provider.complete(
        LLMRequest(
            model="gpt-5",
            system="Be concise.",
            messages=[LLMMessage(role="user", content="Say ready.")],
            max_tokens=128,
        )
    )

    assert captured[0]["store"] is False
    assert captured[0]["instructions"] == "Be concise."
    assert captured[0]["include"] == ["reasoning.encrypted_content"]
    assert "temperature" not in captured[0]

    assert response.content == "ready"
    # 1000 total input tokens (400 cached counted once, 600 uncached).
    assert response.usage.input_tokens == 1000
    assert response.usage.output_tokens == 200
    expected_cost = (600 * 1.25 + 400 * 0.125 + 200 * 10.0) / 1_000_000
    assert response.cost_usd == pytest.approx(expected_cost)

    with pytest.raises(ConfigurationError, match="no pricing configured"):
        provider.complete(
            LLMRequest(
                model="gpt-unpriced-model",
                messages=[LLMMessage(role="user", content="Hi")],
                max_tokens=64,
            )
        )


def test_openai_provider_redacts_api_key_in_all_errors() -> None:
    for status_code, exc_type in (
        (401, ConfigurationError),
        (400, InvalidInputError),
        (503, DependencyUnavailableError),
    ):
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda _req, code=status_code: httpx.Response(
                    code, json={"error": {"message": f"bad key {FAKE_OPENAI_KEY}"}}
                )
            )
        )
        provider = OpenAIProvider(SecretStr(FAKE_OPENAI_KEY), Pricing.load(), client=client)
        with pytest.raises(exc_type) as info:
            provider.complete(
                LLMRequest(
                    model="gpt-5-mini",
                    messages=[LLMMessage(role="user", content="Hi")],
                    max_tokens=64,
                )
            )
        assert FAKE_OPENAI_KEY not in str(info.value)
        assert FAKE_OPENAI_KEY not in json.dumps(info.value.context)


@pytest.mark.parametrize(
    ("response_status", "call_status", "arguments"),
    [
        ("incomplete", "completed", '{"query":"SELECT 1"}'),
        ("completed", "incomplete", '{"query":"SELECT 1"}'),
        ("incomplete", "incomplete", '{"query":'),
    ],
)
def test_openai_ignores_incomplete_calls_and_preserves_usage(
    response_status: str, call_status: str, arguments: str
) -> None:
    body = {
        "model": "gpt-5",
        "status": response_status,
        "output": [
            {
                "type": "function_call",
                "status": call_status,
                "name": "run_sql_readonly",
                "call_id": "call_partial",
                "arguments": arguments,
            }
        ],
        "usage": {"input_tokens": 100, "output_tokens": 200},
    }
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=body))
    with httpx.Client(transport=transport) as client:
        provider = OpenAIProvider(SecretStr(FAKE_OPENAI_KEY), Pricing.load(), client=client)
        response = provider.complete(
            LLMRequest(
                model="gpt-5",
                messages=[LLMMessage(role="user", content="Count orders.")],
                max_tokens=200,
            )
        )

    assert not response.tool_calls
    assert response.assistant_message is None
    assert response.stop_reason == response_status
    assert response.usage.total_tokens == 300
    assert response.cost_usd == pytest.approx((100 * 1.25 + 200 * 10) / 1_000_000)


def test_openai_sql_agent_retry_sends_function_call_output_and_preserves_reasoning() -> None:
    captured_payloads: list[dict[str, Any]] = []
    responses = [
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "reasoning",
                    "id": "rs_sql_1",
                    "encrypted_content": "enc_sql_reasoning_turn1",
                    "summary": [],
                },
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_sql_1",
                    "name": SUBMIT_SQL_TOOL,
                    "arguments": json.dumps(
                        {"sql": "DELETE FROM raw.orders", "explanation": "Invalid delete."}
                    ),
                },
            ],
            "usage": {"input_tokens": 200, "output_tokens": 50},
        },
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "id": "fc_2",
                    "call_id": "call_sql_2",
                    "name": SUBMIT_SQL_TOOL,
                    "arguments": json.dumps(
                        {
                            "sql": "SELECT count(*) AS n FROM raw.orders",
                            "explanation": "Counts orders.",
                        }
                    ),
                }
            ],
            "usage": {
                "input_tokens": 350,
                "output_tokens": 40,
                "input_tokens_details": {"cached_tokens": 150},
            },
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(req.content))
        return httpx.Response(200, json=responses[len(captured_payloads) - 1])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAIProvider(SecretStr(FAKE_OPENAI_KEY), Pricing.load(), client=client)

    class StubTools:
        def __init__(self) -> None:
            self.calls = 0

        def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput:
            self.calls += 1
            if self.calls == 1:
                raise InvalidInputError("only SELECT statements are allowed")
            return RunSqlOutput(columns=("n",), rows=((7,),), truncated=False, elapsed_ms=1.0)

    class FakeRecorder:
        def __init__(self) -> None:
            self.run_id = new_id()

        def start(self, agent: str, model: str, *, incident_id: UUID | None = None) -> UUID:
            return self.run_id

        def complete(self, run_id: UUID, prov: Any, request: LLMRequest, **kw: Any) -> Any:
            return prov.complete(request)

        @contextmanager
        def step(self, run_id: UUID, step_type: str, inputs: dict[str, Any], **kw: Any) -> Any:
            yield MagicMock()

        def finish(self, run_id: UUID, outcome: str, **kw: Any) -> None:
            return None

    catalog = (
        CatalogTable(
            node_id="raw.orders",
            layer="raw",
            name="orders",
            description="Orders table.",
            columns=(CatalogColumn(name="order_id", data_type="bigint"),),
        ),
    )
    agent = SqlAgent(
        MagicMock(),
        provider,
        StubTools(),  # type: ignore[arg-type]
        "gpt-5",
        BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal(1)),
    )
    agent._recorder = FakeRecorder()  # type: ignore[assignment]

    with (
        patch("datapulse_agents.sql.agent.session_scope") as scope,
        patch("datapulse_agents.sql.agent.load_catalog", return_value=catalog),
    ):
        scope.return_value.__enter__.return_value = MagicMock()
        answer = agent.ask("How many orders?")

    assert answer.status == "succeeded"
    assert answer.attempts == 2
    assert answer.result is not None
    assert answer.result.rows == ((7,),)

    # Verify turn 2 preserved reasoning item + function_call + matching function_call_output.
    turn2_input = captured_payloads[1]["input"]
    assert any(
        item.get("type") == "reasoning"
        and item.get("encrypted_content") == "enc_sql_reasoning_turn1"
        for item in turn2_input
    )
    assert any(
        item.get("type") == "function_call_output" and item.get("call_id") == "call_sql_1"
        for item in turn2_input
    )


def test_openai_rca_multi_tool_continuity_with_store_false() -> None:
    captured_payloads: list[dict[str, Any]] = []
    sql = "SELECT count(*) FROM raw.orders WHERE amount IS NULL"
    responses = [
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "reasoning",
                    "id": "rs_rca_1",
                    "encrypted_content": "enc_rca_reasoning_1",
                    "summary": [],
                },
                {
                    "type": "function_call",
                    "id": "fc_lin",
                    "call_id": "call_lin_1",
                    "name": "get_lineage",
                    "arguments": json.dumps(
                        {"node_id": "raw.orders", "direction": "up", "depth": 2}
                    ),
                },
                {
                    "type": "function_call",
                    "id": "fc_sql",
                    "call_id": "call_sql_1",
                    "name": "run_sql_readonly",
                    "arguments": json.dumps({"query": sql}),
                },
            ],
            "usage": {"input_tokens": 300, "output_tokens": 80},
        },
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "id": "fc_hyp",
                    "call_id": "call_hyp_1",
                    "name": SUBMIT_HYPOTHESIS_TOOL,
                    "arguments": json.dumps(
                        {
                            "root_node": "source.orders",
                            "category": "schema_change",
                            "explanation": "Upstream renamed amount to amount_cents.",
                            "evidence": [
                                {"kind": "query", "summary": "5 NULL amounts", "query": sql},
                                {
                                    "kind": "lineage",
                                    "summary": "source.orders -> raw.orders",
                                    "tool_call_id": "call_lin_1",
                                },
                            ],
                            "confidence": 0.92,
                        }
                    ),
                }
            ],
            "usage": {"input_tokens": 500, "output_tokens": 90},
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(req.content))
        return httpx.Response(200, json=responses[len(captured_payloads) - 1])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAIProvider(SecretStr(FAKE_OPENAI_KEY), Pricing.load(), client=client)

    class StubTools:
        specs = (
            ToolSpec(name="get_lineage", description="lineage", input_schema={"type": "object"}),
            ToolSpec(name="run_sql_readonly", description="sql", input_schema={"type": "object"}),
        )

        def invoke(self, call: ToolCall) -> Any:
            if call.name == "get_lineage":
                return GetLineageOutput(
                    version=1,
                    nodes=(
                        LineageNodeOutput(
                            node_id="source.orders",
                            kind="source",
                            layer="source",
                            parent_node_id=None,
                        ),
                        LineageNodeOutput(
                            node_id="raw.orders", kind="table", layer="raw", parent_node_id=None
                        ),
                    ),
                    edges=(
                        LineageEdgeOutput(
                            upstream="source.orders", downstream="raw.orders", origin="openlineage"
                        ),
                    ),
                )
            return self.run_sql_readonly(RunSqlInput(query=call.arguments["query"]))

        def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput:
            return RunSqlOutput(columns=("cnt",), rows=((5,),), truncated=False, elapsed_ms=1.0)

    class FakeRecorder:
        def complete(self, run_id: UUID, prov: Any, request: LLMRequest, **kw: Any) -> Any:
            return prov.complete(request)

        def call_tool(self, run_id: UUID, tools: Any, call: ToolCall, **kw: Any) -> LLMMessage:
            return untrusted_tool_result(call.id, tools.invoke(call))

        @contextmanager
        def step(self, run_id: UUID, step_type: str, inputs: dict[str, Any], **kw: Any) -> Any:
            yield MagicMock()

        def finish(self, run_id: UUID, outcome: str, **kw: Any) -> None:
            return None

    incident_id = new_id()
    incident = Incident(
        id=incident_id,
        title="Orders drift",
        status="investigating",
        severity="high",
        candidate_root_node="raw.orders",
        detected_at=datetime.now(UTC),
    )

    class FakeSession:
        def __enter__(self) -> "FakeSession":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def get(self, model: type[Any], key: UUID, **kw: Any) -> Any:
            return incident if model is Incident and key == incident_id else None

        def add(self, obj: Any) -> None:
            return None

        def commit(self) -> None:
            return None

        def rollback(self) -> None:
            return None

        def close(self) -> None:
            return None

    graph = build_rca_graph(
        lambda: FakeSession(),  # type: ignore[arg-type]
        provider,
        StubTools(),  # type: ignore[arg-type]
        FakeRecorder(),  # type: ignore[arg-type]
        "gpt-5",
    )
    initial: RCAState = {
        "incident_id": incident_id,
        "run_id": new_id(),
        "context": RCAContext(
            incident=RCAIncident(
                id=incident_id,
                title="Orders drift",
                status="investigating",
                severity="high",
                candidate_root_node="raw.orders",
                detected_at=datetime.now(UTC),
            ),
            signals=(
                RCASignal(
                    source="anomaly",
                    dataset="raw.orders",
                    signal="schema_change",
                    severity="high",
                    value=1.0,
                ),
            ),
        ),
        "messages": [],
        "pending_tool_calls": [],
        "query_digests": {},
        "observed_evidence": {},
    }
    final = graph.invoke(initial)
    assert final["result"].outcome == "accepted"
    assert final["result"].hypothesis.root_node == "source.orders"

    # Turn 2 must include reasoning item and BOTH function_call_output items with matching call_ids.
    turn2_input = captured_payloads[1]["input"]
    assert captured_payloads[1]["store"] is False
    assert any(
        item.get("type") == "reasoning" and item.get("encrypted_content") == "enc_rca_reasoning_1"
        for item in turn2_input
    )
    outputs = [item for item in turn2_input if item.get("type") == "function_call_output"]
    assert {o["call_id"] for o in outputs} == {"call_lin_1", "call_sql_1"}
