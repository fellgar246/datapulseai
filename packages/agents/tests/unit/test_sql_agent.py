"""Unit tests for the SQL assistant agent, catalog selection, and 1x guardrail retry."""

import json
from contextlib import contextmanager
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from datapulse_agents.llm.anthropic import AnthropicProvider
from datapulse_agents.llm.pricing import Pricing
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.sql import (
    PROMPT_VERSION,
    SUBMIT_SQL_TOOL,
    CatalogColumn,
    CatalogTable,
    SqlAgent,
    load_prompt,
    select_relevant_tables,
)
from datapulse_agents.tools.models import RunSqlInput, RunSqlOutput
from datapulse_core.errors import ConfigurationError, InvalidInputError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall

pytestmark = pytest.mark.unit


def _sample_catalog() -> tuple[CatalogTable, ...]:
    return (
        CatalogTable(
            node_id="marts.daily_revenue",
            layer="marts",
            name="daily_revenue",
            description="Daily gross sales and order count aggregated by country.",
            columns=(
                CatalogColumn(name="order_date", data_type="date"),
                CatalogColumn(name="country", data_type="varchar"),
                CatalogColumn(name="gross_revenue", data_type="double"),
            ),
        ),
        CatalogTable(
            node_id="staging.stg_orders",
            layer="staging",
            name="stg_orders",
            description="Cleaned order transactions with status and totals.",
            columns=(
                CatalogColumn(name="order_id", data_type="bigint"),
                CatalogColumn(name="amount", data_type="double"),
            ),
        ),
        CatalogTable(
            node_id="raw.customers",
            layer="raw",
            name="customers",
            description="Raw customer signup directory and loyalty tier.",
            columns=(
                CatalogColumn(name="customer_id", data_type="bigint"),
                CatalogColumn(name="email", data_type="varchar", is_pii=True),
            ),
        ),
        CatalogTable(
            node_id="raw.products",
            layer="raw",
            name="products",
            description="Product catalog with SKU and unit price.",
            columns=(
                CatalogColumn(name="sku", data_type="varchar"),
                CatalogColumn(name="unit_price", data_type="double"),
            ),
        ),
    )


class ScriptedProvider:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return self._responses.pop(0)


class StubTools:
    def __init__(self, responses: list[RunSqlOutput | Exception]) -> None:
        self._responses = list(responses)
        self.queries: list[str] = []

    def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput:
        self.queries.append(request.query)
        outcome = self._responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeRecorder:
    def __init__(self) -> None:
        self.run_id = new_id()
        self.finished: list[tuple[UUID, str, str | None]] = []

    def start(self, agent: str, model: str, *, incident_id: UUID | None = None) -> UUID:
        assert agent == "sql"
        return self.run_id

    def complete(
        self,
        run_id: UUID,
        provider: Any,
        request: LLMRequest,
        *,
        partial_summary: str | None = None,
    ) -> LLMResponse:
        return provider.complete(request)

    @contextmanager
    def step(
        self,
        run_id: UUID,
        step_type: str,
        inputs: dict[str, Any],
        *,
        name: str | None = None,
        partial_summary: str | None = None,
    ) -> Any:
        yield MagicMock()

    def finish(
        self,
        run_id: UUID,
        outcome: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        session: Any = None,
    ) -> None:
        self.finished.append((run_id, outcome, error))


def _sql_response(sql: str, explanation: str) -> LLMResponse:
    return LLMResponse(
        model="test-reasoning",
        content="",
        tool_calls=[
            ToolCall(
                id="tc_sql",
                name=SUBMIT_SQL_TOOL,
                arguments={"sql": sql, "explanation": explanation},
            )
        ],
        usage=LLMUsage(input_tokens=80, output_tokens=30),
        cost_usd=0.0005,
    )


def test_select_relevant_tables_filters_by_name_and_description() -> None:
    catalog = _sample_catalog()

    by_desc = select_relevant_tables("What is daily gross sales by country?", catalog)
    assert [t.node_id for t in by_desc] == ["marts.daily_revenue"]

    by_name = select_relevant_tables("List product SKUs and unit prices", catalog)
    assert [t.node_id for t in by_name] == ["raw.products"]

    fallback = select_relevant_tables("Hello world", catalog, max_tables=2)
    assert [t.node_id for t in fallback] == ["marts.daily_revenue", "staging.stg_orders"]


def test_sql_prompts_are_versioned_in_files() -> None:
    for name in ("system", "ask", "retry"):
        assert len(load_prompt(name, PROMPT_VERSION)) > 20
    with pytest.raises(ConfigurationError):
        load_prompt("system", "v999")


def test_sql_agent_includes_only_relevant_tables_and_returns_query_result_and_explanation() -> None:
    catalog = _sample_catalog()
    provider = ScriptedProvider(
        [
            _sql_response(
                "SELECT country, sum(gross_revenue) FROM marts.daily_revenue GROUP BY country",
                "Sums daily gross revenue per country.",
            )
        ]
    )
    tools = StubTools(
        [
            RunSqlOutput(
                columns=("country", "total"),
                rows=(("MX", 1200.5),),
                truncated=False,
                elapsed_ms=2.0,
            )
        ]
    )
    agent = SqlAgent(
        MagicMock(),
        provider,
        tools,  # type: ignore[arg-type]
        "test-reasoning",
        BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal(1)),
    )
    recorder = FakeRecorder()
    agent._recorder = recorder  # type: ignore[assignment]

    with (
        patch("datapulse_agents.sql.agent.session_scope") as scope,
        patch("datapulse_agents.sql.agent.load_catalog", return_value=catalog),
    ):
        scope.return_value.__enter__.return_value = MagicMock()
        answer = agent.ask("What is daily gross sales by country?")

    assert answer.status == "succeeded"
    assert answer.attempts == 1
    assert answer.selected_tables == ("marts.daily_revenue",)
    assert answer.result is not None
    assert answer.result.rows == (("MX", 1200.5),)
    assert answer.explanation == "Sums daily gross revenue per country."
    # Verify irrelevant tables were excluded from the prompt.
    prompt_text = str(provider.requests[0].messages[0].content)
    assert "marts.daily_revenue" in prompt_text
    assert "raw.products" not in prompt_text
    assert "raw.customers" not in prompt_text
    assert recorder.finished == [(recorder.run_id, "succeeded", None)]


def test_sql_agent_retries_once_on_guardrail_rejection_and_succeeds() -> None:
    catalog = _sample_catalog()
    model = "claude-sonnet-5-5"
    requests: list[list[dict[str, Any]]] = []
    sql = iter(["DELETE FROM raw.products", "SELECT count(*) AS n FROM raw.products"])

    def respond(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        requests.append(messages)
        if len(requests) == 2:
            previous = messages[-2]["content"][0]
            result = messages[-1]["content"][0]
            assert previous["type"] == "tool_use"
            assert result["type"] == "tool_result"
            assert result["tool_use_id"] == previous["id"]
            assert result["is_error"] is True
            assert "only SELECT statements are allowed" in result["content"]
        return httpx.Response(
            200,
            json={
                "model": model,
                "usage": {"input_tokens": 50, "output_tokens": 20},
                "stop_reason": "tool_use",
                "content": [
                    {
                        "type": "tool_use",
                        "id": f"toolu_{len(requests)}",
                        "name": SUBMIT_SQL_TOOL,
                        "input": {"sql": next(sql), "explanation": "Product totals"},
                    }
                ],
            },
        )

    tools = StubTools(
        [
            InvalidInputError("only SELECT statements are allowed"),
            RunSqlOutput(columns=("n",), rows=((15,),), truncated=False, elapsed_ms=1.0),
        ]
    )
    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as http_client,
        patch("datapulse_agents.sql.agent.session_scope") as scope,
        patch("datapulse_agents.sql.agent.load_catalog", return_value=catalog),
    ):
        agent = SqlAgent(
            MagicMock(),
            AnthropicProvider(SecretStr("test-key"), Pricing.load(), client=http_client),
            tools,  # type: ignore[arg-type]
            model,
            BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal(1)),
        )
        agent._recorder = FakeRecorder()  # type: ignore[assignment]
        scope.return_value.__enter__.return_value = MagicMock()
        answer = agent.ask("How many products are in the catalog?")

    assert answer.status == "succeeded"
    assert answer.attempts == 2
    assert answer.rejection_reason is None
    assert answer.result is not None
    assert answer.result.rows == ((15,),)
    assert len(requests) == 2


def test_sql_agent_returns_rejection_reason_after_second_guardrail_failure() -> None:
    catalog = _sample_catalog()
    provider = ScriptedProvider(
        [
            _sql_response("DROP TABLE raw.products", "Drop table."),
            _sql_response("SELECT * FROM sim.fault_log", "Read forbidden schema."),
        ]
    )
    tools = StubTools(
        [
            InvalidInputError("only SELECT statements are allowed"),
            InvalidInputError("schema 'sim' is not allowed"),
        ]
    )
    agent = SqlAgent(
        MagicMock(),
        provider,
        tools,  # type: ignore[arg-type]
        "test-reasoning",
        BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal(1)),
    )
    recorder = FakeRecorder()
    agent._recorder = recorder  # type: ignore[assignment]

    with (
        patch("datapulse_agents.sql.agent.session_scope") as scope,
        patch("datapulse_agents.sql.agent.load_catalog", return_value=catalog),
    ):
        scope.return_value.__enter__.return_value = MagicMock()
        answer = agent.ask("Show product catalog")

    assert answer.status == "rejected"
    assert answer.attempts == 2
    assert answer.result is None
    assert answer.rejection_reason == "schema 'sim' is not allowed"
    assert len(provider.requests) == 2
    assert recorder.finished == [(recorder.run_id, "failed", "invalid_input")]
