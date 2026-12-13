"""End-to-end security test: no workflow produces warehouse writes without human approval."""

from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from scripts.seed_users import seed_demo_users
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.rca import RCAAgent
from datapulse_agents.rca.prompts import SUBMIT_HYPOTHESIS_TOOL
from datapulse_agents.remediation import RemediationAgent
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.tools import AgentTools
from datapulse_core.approvals import ApprovalService
from datapulse_core.db.tables import Dataset, Incident, QualityRule, User
from datapulse_core.errors import PermissionDeniedError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_executor import PlanExecutor, dry_run_plan
from datapulse_quality.schema import RangeRule

pytestmark = pytest.mark.integration


@pytest.fixture
def api_sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
    engine = migrated.engine_for("datapulse_api")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory.begin() as session:
            seed_demo_users(session)
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def agent_sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
    engine = migrated.engine_for("datapulse_agent")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def executor_sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
    engine = migrated.engine_for("datapulse_executor")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_full_rca_remediation_dry_run_pipeline_never_writes_before_quorum_approval(
    api_sessions: sessionmaker[Session],
    agent_sessions: sessionmaker[Session],
    executor_sessions: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    table_name = f"sec_rev_{new_id().hex[-8:]}"
    node_id = f"marts.{table_name}"
    wh_path = tmp_path / "e2e_sec.duckdb"

    wh = DuckDBWarehouse(wh_path)
    wh.execute("CREATE SCHEMA IF NOT EXISTS marts")
    wh.execute("CREATE SCHEMA IF NOT EXISTS sandbox")
    wh.execute(f"CREATE TABLE {node_id} (day DATE, revenue DOUBLE)")
    wh.execute(f"INSERT INTO {node_id} VALUES ('2026-12-01', 10000.0), ('2026-12-02', 20000.0)")
    original_rows = wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows
    wh.close()

    rule = RangeRule(
        id=f"{node_id}.revenue_range",
        type="range",
        column="revenue",
        min=0,
        max=500,
        severity="high",
    )
    incident_id = new_id()
    with api_sessions.begin() as session:
        ds = Dataset(node_id=node_id, layer="marts", name=table_name)
        session.add(ds)
        session.flush()
        session.add(
            QualityRule(
                dataset_id=ds.id,
                rule_key=rule.id,
                version=1,
                origin="yaml",
                rule_type=rule.type,
                severity=rule.severity,
                definition=rule.model_dump(mode="json"),
                is_enabled=True,
            )
        )
        session.add(
            Incident(
                id=incident_id,
                title="Revenue scaled 100x",
                status="investigating",
                severity="high",
                candidate_root_node=node_id,
                detected_at=datetime.now(UTC),
            )
        )

    # 1. Run RCA agent (read-only).
    class ScriptedRCA:
        def __init__(self) -> None:
            self.turn = 0

        def complete(self, request: LLMRequest) -> LLMResponse:
            self.turn += 1
            if self.turn == 1:
                return LLMResponse(
                    model=request.model,
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="toolu_q1",
                            name="run_sql_readonly",
                            arguments={"query": f"SELECT AVG(revenue) AS avg_rev FROM {node_id}"},
                        ),
                        ToolCall(
                            id="toolu_q2",
                            name="run_sql_readonly",
                            arguments={
                                "query": f"SELECT COUNT(*) AS high_rows FROM {node_id} "
                                "WHERE revenue > 500"
                            },
                        ),
                    ],
                    usage=LLMUsage(input_tokens=50, output_tokens=20),
                    cost_usd=0.0001,
                )
            return LLMResponse(
                model=request.model,
                content="",
                tool_calls=[
                    ToolCall(
                        id="toolu_h",
                        name=SUBMIT_HYPOTHESIS_TOOL,
                        arguments={
                            "root_node": node_id,
                            "category": "schema_change",
                            "explanation": "Revenue values are 100x expected scale.",
                            "evidence": [
                                {
                                    "kind": "query",
                                    "summary": "AVG(revenue) is 15000.",
                                    "query": f"SELECT AVG(revenue) AS avg_rev FROM {node_id}",
                                    "tool_call_id": "toolu_q1",
                                },
                                {
                                    "kind": "query",
                                    "summary": "2 rows exceed max revenue 500.",
                                    "query": f"SELECT COUNT(*) AS high_rows FROM {node_id} "
                                    "WHERE revenue > 500",
                                    "tool_call_id": "toolu_q2",
                                },
                            ],
                            "confidence": 0.92,
                        },
                    )
                ],
                usage=LLMUsage(input_tokens=80, output_tokens=60),
                cost_usd=0.0002,
            )

    tools = AgentTools(agent_sessions, AgentSqlReader(lambda: DuckDBWarehouse.for_agent(wh_path)))
    rca_res = RCAAgent(
        api_sessions,
        ScriptedRCA(),
        tools,
        "claude-sonnet-4-6",
        BudgetLimits(max_steps=8, max_tokens=20_000, max_cost_usd=Decimal("0.50")),
    ).run(incident_id)
    assert rca_res.outcome == "accepted"

    # 2. Propose remediation plan.
    class ScriptedRem:
        def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(
                model=request.model,
                content="",
                tool_calls=[
                    ToolCall(
                        id="toolu_rem",
                        name=request.tools[0].name,
                        arguments={
                            "action": "sql_patch",
                            "target_nodes": [node_id],
                            "statements": [f"UPDATE {node_id} SET revenue = revenue / 100"],
                            "rollback": [f"UPDATE {node_id} SET revenue = revenue * 100"],
                            "rationale": "Divide revenue by 100.",
                        },
                    )
                ],
                usage=LLMUsage(input_tokens=40, output_tokens=40),
                cost_usd=0.0001,
            )

    rem_res = RemediationAgent(
        api_sessions,
        ScriptedRem(),
        "claude-sonnet-4-6",
        BudgetLimits(max_steps=3, max_tokens=10_000, max_cost_usd=Decimal("0.50")),
    ).propose(incident_id)
    assert rem_res.plan.risk == "high"
    assert rem_res.plan.requires_approvers == 2

    # 3. Sandbox dry-run + direct execution attempts without full quorum: ZERO prod writes.
    rw_wh = DuckDBWarehouse(wh_path)
    try:
        summary = dry_run_plan(api_sessions, rw_wh, rem_res.plan_id)
        assert summary.passed is True
        assert rw_wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows == original_rows

        executor = PlanExecutor(executor_sessions, rw_wh)
        with pytest.raises(PermissionDeniedError):
            executor.execute(rem_res.plan_id)
        assert rw_wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows == original_rows

        # 1st approval only -> still blocked, zero prod writes.
        with api_sessions.begin() as session:
            app1 = session.scalar(select(User).where(User.email == "approver1@datapulse.local"))
            assert app1 is not None
            ApprovalService().approve(
                session, plan_id=rem_res.plan_id, user_id=app1.id, actor=app1.email
            )
        with pytest.raises(PermissionDeniedError):
            executor.execute(rem_res.plan_id)
        assert rw_wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows == original_rows

        # 2nd distinct approval -> quorum met -> NOW execution promotes cleanly.
        with api_sessions.begin() as session:
            app2 = session.scalar(select(User).where(User.email == "approver2@datapulse.local"))
            assert app2 is not None
            ApprovalService().approve(
                session, plan_id=rem_res.plan_id, user_id=app2.id, actor=app2.email
            )
        exec_res = executor.execute(rem_res.plan_id)
        assert exec_res.outcome == "promoted"
        assert rw_wh.query(f"SELECT revenue FROM {node_id} ORDER BY day").rows == (
            (100.0,),
            (200.0,),
        )
    finally:
        rw_wh.close()
