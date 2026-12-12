"""Integration test exercising OpenAIProvider (MockTransport) with Postgres and DuckDB."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.llm import build_llm_provider
from datapulse_agents.rca import RCAAgent
from datapulse_agents.rca.prompts import SUBMIT_HYPOTHESIS_TOOL
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.sql import SUBMIT_SQL_TOOL, SqlAgent
from datapulse_agents.tools import AgentTools
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import (
    AgentRun,
    Dataset,
    DatasetColumn,
    Incident,
    LineageEdge,
    LineageNode,
)
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.integration
FAKE_KEY = "sk-synthetic-integration-key"


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def agent_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_agent")
    try:
        yield engine
    finally:
        engine.dispose()


def test_openai_provider_runs_sql_retry_and_rca_against_postgres_and_duckdb(
    migrated: Database, api_engine: Engine, agent_engine: Engine, tmp_path: Path
) -> None:
    wh_path = tmp_path / "openai_it.duckdb"
    conn = duckdb.connect(str(wh_path))
    try:
        conn.execute("CREATE SCHEMA raw")
        conn.execute("CREATE TABLE raw.orders (order_id INT, amount DOUBLE)")
        conn.execute("INSERT INTO raw.orders VALUES (1, 10.0), (2, NULL), (3, NULL)")
    finally:
        conn.close()

    with Session(api_engine) as session, session.begin():
        ds = session.scalar(select(Dataset).where(Dataset.node_id == "raw.orders"))
        if ds is None:
            ds = Dataset(node_id="raw.orders", layer="raw", name="orders", description="Orders")
            session.add(ds)
            session.flush()
            session.add(
                DatasetColumn(dataset_id=ds.id, name="order_id", data_type="integer", ordinal=1)
            )
            session.add(
                DatasetColumn(dataset_id=ds.id, name="amount", data_type="double", ordinal=2)
            )
        nodes: dict[str, LineageNode] = {}
        for nid, kind, layer in (
            ("source.orders", "source", "source"),
            ("raw.orders", "table", "raw"),
        ):
            node = session.scalar(select(LineageNode).where(LineageNode.node_id == nid))
            if node is None:
                node = LineageNode(node_id=nid, kind=kind, layer=layer)
                session.add(node)
            nodes[nid] = node
        session.flush()
        edge = session.scalar(
            select(LineageEdge).where(
                LineageEdge.upstream_id == nodes["source.orders"].id,
                LineageEdge.downstream_id == nodes["raw.orders"].id,
            )
        )
        if edge is None:
            session.add(
                LineageEdge(
                    upstream_id=nodes["source.orders"].id,
                    downstream_id=nodes["raw.orders"].id,
                    origin="openlineage",
                )
            )
        incident = Incident(
            title="OpenAI RCA integration",
            status="investigating",
            severity="high",
            candidate_root_node="raw.orders",
            detected_at=datetime.now(UTC),
        )
        session.add(incident)
        session.flush()
        incident_id = incident.id

    sql_query = "SELECT count(*) AS nulls FROM raw.orders WHERE amount IS NULL"
    wire_replies: list[dict[str, Any]] = [
        # 1. SQL attempt 1 (blocked by guardrails)
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "c_sql_1",
                    "name": SUBMIT_SQL_TOOL,
                    "arguments": json.dumps(
                        {"sql": "DROP TABLE raw.orders", "explanation": "Drop."}
                    ),
                }
            ],
            "usage": {"input_tokens": 100, "output_tokens": 20},
        },
        # 2. SQL attempt 2 (succeeds)
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "c_sql_2",
                    "name": SUBMIT_SQL_TOOL,
                    "arguments": json.dumps(
                        {"sql": sql_query, "explanation": "Counts NULL amounts in raw.orders."}
                    ),
                }
            ],
            "usage": {
                "input_tokens": 180,
                "output_tokens": 25,
                "input_tokens_details": {"cached_tokens": 80},
            },
        },
        # 3. RCA plan -> 2 tools
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "reasoning",
                    "id": "rs_it_1",
                    "encrypted_content": "enc_it_1",
                    "summary": [],
                },
                {
                    "type": "function_call",
                    "call_id": "c_rca_lin",
                    "name": "get_lineage",
                    "arguments": json.dumps(
                        {"node_id": "raw.orders", "direction": "up", "depth": 2}
                    ),
                },
                {
                    "type": "function_call",
                    "call_id": "c_rca_sql",
                    "name": "run_sql_readonly",
                    "arguments": json.dumps({"query": sql_query}),
                },
            ],
            "usage": {"input_tokens": 250, "output_tokens": 60},
        },
        # 4. RCA hypothesis
        {
            "model": "gpt-5",
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "c_rca_hyp",
                    "name": SUBMIT_HYPOTHESIS_TOOL,
                    "arguments": json.dumps(
                        {
                            "root_node": "source.orders",
                            "category": "schema_change",
                            "explanation": "Upstream source.orders stopped populating amount.",
                            "evidence": [
                                {"kind": "query", "summary": "2 NULL amounts", "query": sql_query},
                                {
                                    "kind": "lineage",
                                    "summary": "source.orders -> raw.orders",
                                    "tool_call_id": "c_rca_lin",
                                },
                            ],
                            "confidence": 0.9,
                        }
                    ),
                }
            ],
            "usage": {"input_tokens": 420, "output_tokens": 70},
        },
    ]
    idx = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal idx
        body = wire_replies[idx]
        idx += 1
        return httpx.Response(200, json=body)

    settings = Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "fixture-value",
            "warehouse_path": wh_path,
            "llm_provider": "openai",
            "llm_mode": "live",
            "llm_model_reasoning": "gpt-5",
            "llm_model_fast": "gpt-5-mini",
            "OPENAI_API_KEY": FAKE_KEY,
        }
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = build_llm_provider(settings, client=client)
    tools = AgentTools(
        create_session_factory(agent_engine),
        AgentSqlReader(lambda: DuckDBWarehouse.for_agent(wh_path)),
    )
    limits = BudgetLimits.from_settings(settings)

    sql_answer = SqlAgent(create_session_factory(api_engine), provider, tools, "gpt-5", limits).ask(
        "Count null amounts in raw.orders"
    )
    assert sql_answer.status == "succeeded"
    assert sql_answer.attempts == 2
    assert sql_answer.result is not None
    assert sql_answer.result.rows == ((2,),)

    rca_result = RCAAgent(create_session_factory(api_engine), provider, tools, "gpt-5", limits).run(
        incident_id
    )
    assert rca_result.outcome == "accepted"
    assert rca_result.hypothesis is not None
    assert rca_result.hypothesis.root_node == "source.orders"

    with Session(api_engine) as session:
        runs = list(session.scalars(select(AgentRun).where(AgentRun.model == "gpt-5")))
        assert {r.agent for r in runs} >= {"sql", "rca"}
        assert all(r.cost_usd > 0 for r in runs)
