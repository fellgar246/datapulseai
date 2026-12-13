"""Integration tests for reopening rejected investigations with reviewer feedback."""

from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from scripts.seed_users import seed_demo_users
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_agents.rca import RCAAgent, reopen_with_feedback
from datapulse_agents.rca.prompts import ESCALATE_INCIDENT_TOOL
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.tools import AgentTools
from datapulse_core.approvals import ApprovalService
from datapulse_core.db.tables import Incident, IncidentEvent, RemediationPlan, User
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.integration


class CapturingRCAProvider:
    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model=request.model,
            content="",
            tool_calls=[
                ToolCall(
                    id="toolu_esc",
                    name=ESCALATE_INCIDENT_TOOL,
                    arguments={
                        "reason": "Escalating after reviewing human feedback.",
                        "checked_nodes": ["marts.daily_revenue"],
                    },
                )
            ],
            usage=LLMUsage(input_tokens=100, output_tokens=40),
            cost_usd=0.0002,
        )


@pytest.fixture
def sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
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


def test_reopen_with_feedback_transitions_incident_and_injects_reviewer_comment_into_rca(
    sessions: sessionmaker[Session],
    agent_sessions: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    comment = "Scope the fix to country='MX' only — US revenue is already in USD."
    incident_id = new_id()
    plan_id = new_id()

    with sessions.begin() as session:
        reviewer = session.scalar(select(User).where(User.email == "approver1@datapulse.local"))
        assert reviewer is not None
        session.add(
            Incident(
                id=incident_id,
                title="Revenue spike in MX orders",
                status="proposed",
                severity="high",
                candidate_root_node="marts.daily_revenue",
                detected_at=datetime.now(UTC),
            )
        )
        session.flush()
        session.add(
            RemediationPlan(
                id=plan_id,
                incident_id=incident_id,
                action="sql_patch",
                target_nodes=["marts.daily_revenue"],
                statements=["UPDATE marts.daily_revenue SET revenue = revenue / 17.35"],
                rollback=["UPDATE marts.daily_revenue SET revenue = revenue * 17.35"],
                risk="high",
                requires_approvers=2,
                rationale="Convert MXN to USD.",
                status="proposed",
            )
        )
        session.flush()
        ApprovalService().reject(
            session,
            plan_id=plan_id,
            user_id=reviewer.id,
            actor=reviewer.email,
            comment=comment,
        )

    # Reopen the rejected incident with reviewer feedback.
    with sessions.begin() as session:
        feedback = reopen_with_feedback(session, incident_id=incident_id, actor="api")
        assert len(feedback) == 1
        assert feedback[0].comment == comment
        assert feedback[0].reviewer == "approver1@datapulse.local"

    with sessions() as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "investigating"
        events = list(
            session.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == incident_id))
        )
        assert any(
            e.event_type == "incident.status_changed"
            and e.from_status == "rejected"
            and e.to_status == "investigating"
            for e in events
        )
        reopen_events = [e for e in events if e.event_type == "rca.reopened_with_feedback"]
        assert len(reopen_events) == 1
        assert reopen_events[0].payload["comments"][0]["comment"] == comment

    # Run a new RCA and confirm the reviewer's comment appears as a dedicated message.
    wh_path = tmp_path / "feedback.duckdb"
    wh = DuckDBWarehouse(wh_path)
    wh.close()

    provider = CapturingRCAProvider()
    tools = AgentTools(agent_sessions, AgentSqlReader(lambda: DuckDBWarehouse.for_agent(wh_path)))
    agent = RCAAgent(
        sessions,
        provider,
        tools,
        "claude-sonnet-4-6",
        BudgetLimits(max_steps=5, max_tokens=10_000, max_cost_usd=Decimal("0.50")),
    )
    agent.run(incident_id)

    assert len(provider.requests) >= 1
    first_messages = provider.requests[0].messages
    assert len(first_messages) == 2
    reviewer_msg: Any = first_messages[1]
    assert reviewer_msg.role == "user"
    assert isinstance(reviewer_msg.content, str)
    assert "approver1@datapulse.local" in reviewer_msg.content
    assert comment in reviewer_msg.content
