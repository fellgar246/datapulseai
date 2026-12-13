"""Integration tests for RemediationAgent against PostgreSQL."""

from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.remediation import RemediationAgent
from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_core.db.tables import (
    AgentRun,
    DomainEventRecord,
    Incident,
    IncidentEvent,
    RemediationPlan,
)
from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.models import EvidenceItem, RootCauseHypothesis
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


class ScriptedRemediationProvider:
    def __init__(self, arguments: dict[str, Any]) -> None:
        self._arguments = arguments
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model=request.model,
            content="",
            tool_calls=[
                ToolCall(
                    id="toolu_remediation",
                    name=request.tools[0].name,
                    arguments=self._arguments,
                )
            ],
            usage=LLMUsage(input_tokens=120, output_tokens=60),
            cost_usd=0.0005,
        )


@pytest.fixture
def sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
    engine = migrated.engine_for("datapulse_api")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed_incident(
    sessions: sessionmaker[Session],
    *,
    with_hypothesis: bool = True,
    severity: str = "high",
    root_node: str = "marts.daily_revenue",
) -> UUID:
    incident_id = new_id()
    hypothesis = (
        RootCauseHypothesis(
            root_node=root_node,
            category="schema_change",
            explanation="Payment amounts were scaled by 100x.",
            evidence=[
                EvidenceItem(
                    kind="query",
                    summary="Average amount jumped 100x.",
                    query="SELECT AVG(amount) FROM marts.daily_revenue",
                    result_digest="avg=45000",
                ),
                EvidenceItem(
                    kind="lineage",
                    summary="marts.daily_revenue aggregates staging.stg_payments.",
                ),
            ],
            confidence=0.91,
        ).model_dump(mode="json")
        if with_hypothesis
        else None
    )
    with sessions.begin() as session:
        session.add(
            Incident(
                id=incident_id,
                title="Revenue spike detected",
                status="investigating",
                severity=severity,
                candidate_root_node=root_node,
                root_cause_category="schema_change" if with_hypothesis else None,
                hypothesis=hypothesis,
                detected_at=datetime.now(UTC),
            )
        )
    return incident_id


def test_remediation_agent_enforces_high_risk_policy_and_persists_plan(
    sessions: sessionmaker[Session],
) -> None:
    incident_id = _seed_incident(sessions, severity="high", root_node="marts.daily_revenue")
    # LLM attempts to downgrade risk and approvers; policy must override both.
    provider = ScriptedRemediationProvider(
        {
            "action": "sql_patch",
            "target_nodes": ["marts.daily_revenue"],
            "statements": ["UPDATE marts.daily_revenue SET revenue = revenue / 100"],
            "rollback": ["UPDATE marts.daily_revenue SET revenue = revenue * 100"],
            "rationale": "Correct 100x scaling error in marts.daily_revenue.",
            "risk": "low",
            "requires_approvers": 1,
        }
    )
    committed: list[tuple[UUID, str]] = []
    agent = RemediationAgent(
        sessions,
        provider,
        "claude-sonnet-4-6",
        BudgetLimits(max_steps=5, max_tokens=10_000, max_cost_usd=Decimal("0.50")),
        on_commit=lambda inc_id, event_type: committed.append((inc_id, event_type)),
    )

    result = agent.propose(incident_id)

    assert result.plan.action == "sql_patch"
    assert result.plan.risk == "high"
    assert result.plan.requires_approvers == 2
    assert len(result.plan.rollback) == 1
    assert (incident_id, "plan.proposed") in committed

    with sessions() as session:
        plan_row = session.get(RemediationPlan, result.plan_id)
        assert plan_row is not None
        assert plan_row.status == "proposed"
        assert plan_row.risk == "high"
        assert plan_row.requires_approvers == 2
        assert plan_row.rollback == ["UPDATE marts.daily_revenue SET revenue = revenue * 100"]

        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "proposed"

        events = list(
            session.scalars(select(IncidentEvent).where(IncidentEvent.incident_id == incident_id))
        )
        assert any(e.event_type == "plan.proposed" for e in events)
        assert any(
            e.event_type == "incident.status_changed" and e.to_status == "proposed" for e in events
        )

        domain_events = list(
            session.scalars(
                select(DomainEventRecord).where(DomainEventRecord.name == "plan.proposed")
            )
        )
        assert any(
            ev.payload.get("plan_id") == str(result.plan_id) and ev.payload.get("risk") == "high"
            for ev in domain_events
        )

        run = session.get(AgentRun, result.run_id)
        assert run is not None
        assert run.agent == "remediation"
        assert run.outcome == "succeeded"


def test_remediation_agent_sets_single_approver_for_low_risk_action(
    sessions: sessionmaker[Session],
) -> None:
    incident_id = _seed_incident(sessions, severity="medium", root_node="staging.stg_payments")
    provider = ScriptedRemediationProvider(
        {
            "action": "notify_owner",
            "target_nodes": ["staging.stg_payments"],
            "statements": ["NOTIFY payments-team: upstream batch delayed"],
            "rollback": ["RESOLVE notification ticket for payments-team"],
            "rationale": "Notify upstream owner about delayed payment feed.",
        }
    )
    agent = RemediationAgent(
        sessions,
        provider,
        "claude-sonnet-4-6",
        BudgetLimits(max_steps=5, max_tokens=10_000, max_cost_usd=Decimal("0.50")),
    )

    result = agent.propose(incident_id)
    assert result.plan.risk == "low"
    assert result.plan.requires_approvers == 1


def test_remediation_agent_rejects_incident_without_hypothesis(
    sessions: sessionmaker[Session],
) -> None:
    incident_id = _seed_incident(sessions, with_hypothesis=False)
    provider = ScriptedRemediationProvider({})
    agent = RemediationAgent(
        sessions,
        provider,
        "claude-sonnet-4-6",
        BudgetLimits(max_steps=5, max_tokens=10_000, max_cost_usd=Decimal("0.50")),
    )

    with pytest.raises(InvalidInputError, match="hypothesis"):
        agent.propose(incident_id)

    with pytest.raises(NotFoundError):
        agent.propose(new_id())
