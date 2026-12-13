"""Integration tests for POST /api/v1/sql-assistant/ask with PostgreSQL and DuckDB."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest
from evals.agent_benchmarks import score_sql_agent
from evals.metrics.sql import GoldenQuestion
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.sql import SUBMIT_SQL_TOOL, SqlAgent
from datapulse_agents.tools import AgentTools
from datapulse_api.auth import create_access_token
from datapulse_api.main import create_app
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import AgentRun, AgentStep, Dataset, DatasetColumn
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.integration


class ScriptedProvider:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return self._responses.pop(0)


def _reply(sql: str, explanation: str) -> LLMResponse:
    return LLMResponse(
        model="fixture-reasoning",
        content="",
        tool_calls=[
            ToolCall(
                id="tc_sql",
                name=SUBMIT_SQL_TOOL,
                arguments={"sql": sql, "explanation": explanation},
            )
        ],
        usage=LLMUsage(input_tokens=60, output_tokens=25),
        cost_usd=0.0004,
    )


def _seed_warehouse(path: Path) -> None:
    conn = duckdb.connect(str(path))
    try:
        conn.execute("CREATE SCHEMA IF NOT EXISTS raw")
        conn.execute("CREATE SCHEMA IF NOT EXISTS marts")
        conn.execute("CREATE TABLE raw.customers (customer_id INT, email VARCHAR)")
        conn.execute("INSERT INTO raw.customers VALUES (1, 'alice@example.com')")
        conn.execute("CREATE TABLE marts.daily_revenue (country VARCHAR, gross_revenue DOUBLE)")
        conn.execute("INSERT INTO marts.daily_revenue VALUES ('MX', 1500.0), ('US', 3200.0)")
    finally:
        conn.close()


def _seed_catalog(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        for node_id, layer, name, desc, cols in (
            (
                "marts.daily_revenue",
                "marts",
                "daily_revenue",
                "Daily gross revenue by country.",
                [("country", "varchar", False), ("gross_revenue", "double", False)],
            ),
            (
                "raw.customers",
                "raw",
                "customers",
                "Customer directory with email addresses.",
                [("customer_id", "integer", False), ("email", "varchar", True)],
            ),
        ):
            ds = session.scalar(select(Dataset).where(Dataset.node_id == node_id))
            if ds is None:
                ds = Dataset(node_id=node_id, layer=layer, name=name, description=desc)
                session.add(ds)
                session.flush()
                for idx, (col_name, dtype, is_pii) in enumerate(cols, start=1):
                    session.add(
                        DatasetColumn(
                            dataset_id=ds.id,
                            name=col_name,
                            data_type=dtype,
                            ordinal=idx,
                            is_pii=is_pii,
                        )
                    )


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    _seed_catalog(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _build_client(
    migrated: Database,
    api_engine: Engine,
    warehouse_path: Path,
    provider: ScriptedProvider,
) -> Iterator[TestClient]:
    agent_engine = migrated.engine_for("datapulse_agent")
    settings = Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "test-secret",
            "warehouse_path": warehouse_path,
        }
    )
    reader = AgentSqlReader(lambda: DuckDBWarehouse.for_agent(warehouse_path))
    tools = AgentTools(create_session_factory(agent_engine), reader)
    agent = SqlAgent(
        create_session_factory(api_engine),
        provider,
        tools,
        "fixture-reasoning",
        BudgetLimits.from_settings(settings),
    )
    token = create_access_token(
        user_id=new_id(),
        email="engineer@datapulse.local",
        display_name="Test Engineer",
        role="engineer",
        secret=settings.jwt_secret.get_secret_value(),
    )
    try:
        with TestClient(
            create_app(settings, health_checks=[], sql_agent=agent),
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            yield client
    finally:
        agent_engine.dispose()


def test_sql_assistant_runs_guarded_query_masks_pii_and_records_run(
    migrated: Database, api_engine: Engine, tmp_path: Path
) -> None:
    wh = tmp_path / "sql_assistant.duckdb"
    _seed_warehouse(wh)
    provider = ScriptedProvider(
        [
            _reply(
                "SELECT customer_id, email FROM raw.customers ORDER BY customer_id",
                "Lists customers with masked emails.",
            )
        ]
    )
    for client in _build_client(migrated, api_engine, wh, provider):
        resp = client.post(
            "/api/v1/sql-assistant/ask",
            json={"question": "Show customer email directory"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "succeeded"
        assert body["attempts"] == 1
        assert body["selected_tables"] == ["raw.customers"]
        assert body["result"]["rows"] == [[1, None]]
        assert "alice@example.com" not in resp.text

        with Session(api_engine) as session:
            run = session.get(AgentRun, body["run_id"])
            assert run is not None
            assert run.agent == "sql"
            assert run.outcome == "succeeded"
            steps = list(
                session.scalars(
                    select(AgentStep)
                    .where(AgentStep.agent_run_id == run.id)
                    .order_by(AgentStep.position)
                )
            )
            assert [s.step_type for s in steps] == ["reason", "tool"]


def test_sql_assistant_retries_once_after_guardrail_rejection_and_handles_double_rejection(
    migrated: Database, api_engine: Engine, tmp_path: Path
) -> None:
    wh = tmp_path / "sql_retry.duckdb"
    _seed_warehouse(wh)
    provider = ScriptedProvider(
        [
            _reply("DROP TABLE marts.daily_revenue", "Drop revenue."),
            _reply(
                "SELECT country, gross_revenue "
                "FROM marts.daily_revenue ORDER BY gross_revenue DESC",
                "Returns gross revenue by country.",
            ),
            _reply("DELETE FROM marts.daily_revenue", "Delete revenue."),
            _reply("CREATE TABLE marts.bad AS SELECT 1", "Create table."),
        ]
    )
    for client in _build_client(migrated, api_engine, wh, provider):
        recovered = client.post(
            "/api/v1/sql-assistant/ask",
            json={"question": "What is gross revenue by country?"},
        )
        assert recovered.status_code == 200
        rec_body = recovered.json()
        assert rec_body["status"] == "succeeded"
        assert rec_body["attempts"] == 2
        assert rec_body["result"]["rows"] == [["US", 3200.0], ["MX", 1500.0]]

        rejected = client.post(
            "/api/v1/sql-assistant/ask",
            json={"question": "Clear daily revenue"},
        )
        assert rejected.status_code == 200
        rej_body = rejected.json()
        assert rej_body["status"] == "rejected"
        assert rej_body["attempts"] == 2
        assert rej_body["result"] is None
        assert rej_body["rejection_reason"]


def test_sql_benchmark_scores_guarded_agent_output(
    migrated: Database, api_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    question = "What is the total gross revenue?"
    reference = "SELECT sum(gross_revenue) FROM marts.daily_revenue"
    candidate = "SELECT sum(gross_revenue) AS total_amount FROM marts.daily_revenue"
    examples = (
        GoldenQuestion(
            id="sum", category="aggregation", question=question, reference_sql=reference
        ),
        GoldenQuestion(
            id="count",
            category="aggregation",
            question="How many country rows are there?",
            reference_sql="SELECT count(*) FROM marts.daily_revenue",
        ),
    )
    monkeypatch.setattr("evals.agent_benchmarks.load_golden_questions", lambda: examples)
    wh = tmp_path / "benchmark.duckdb"
    _seed_warehouse(wh)
    provider = ScriptedProvider(
        [_reply(candidate, "Adds revenue."), _reply("SELECT 0 AS n", "Returns zero.")]
    )
    agent_engine = migrated.engine_for("datapulse_agent")
    try:
        tools = AgentTools(
            create_session_factory(agent_engine),
            AgentSqlReader(lambda: DuckDBWarehouse.for_agent(wh)),
        )
        agent = SqlAgent(
            create_session_factory(api_engine),
            provider,
            tools,
            "fixture-reasoning",
            BudgetLimits(max_steps=10, max_tokens=5_000, max_cost_usd=Decimal("1")),
        )
        report = score_sql_agent(agent, tools, 0.80)
    finally:
        agent_engine.dispose()

    assert report.execution_accuracy == 0.5
    assert not report.passed
    assert report.results[0].candidate_sql == candidate
    assert report.results[0].matched
    assert not report.results[1].matched
    prompt = str(provider.requests[0].messages[0].content)
    assert question in prompt
    assert reference not in prompt
