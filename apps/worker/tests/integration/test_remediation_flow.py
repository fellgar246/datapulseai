"""Worker remediation chain: accepted RCA, plan, sandbox dry-run, approval, execution."""

import asyncio
from collections.abc import Generator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import duckdb
import pytest
from scripts.seed_users import seed_demo_users
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.approvals import ApprovalService
from datapulse_core.db.tables import (
    AuditLogEntry,
    Dataset,
    Incident,
    IncidentEvent,
    QualityRule,
    RemediationPlan,
    User,
)
from datapulse_core.errors import InvalidTransitionError, PermissionDeniedError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.models import EvidenceItem, RootCauseHypothesis
from datapulse_core.queue.arq import EXECUTE_PLAN_TASK, PROPOSE_REMEDIATION_TASK
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database
from datapulse_quality.schema import UniqueRule
from datapulse_worker import remediation as worker_remediation
from datapulse_worker.tasks import dispatch_task

pytestmark = pytest.mark.integration

# Unique per run: the integration database is shared by the whole test session.
NODE = f"raw.products_{new_id().hex[-8:]}"
DEDUPE_SQL = (
    f"DELETE FROM {NODE} WHERE rowid NOT IN (SELECT MIN(rowid) FROM {NODE} GROUP BY product_id)"
)
PROSE = f"Dry-run a deduplication patch on {NODE}, keeping the latest row per product_id"


def _plan_arguments(statements: list[str]) -> dict[str, Any]:
    return {
        "action": "sql_patch",
        "target_nodes": [NODE],
        "statements": statements,
        "rollback": [f"INSERT INTO {NODE} SELECT * FROM sandbox.products_backup"],
        "rationale": "The products batch was ingested twice; keep one row per product_id.",
    }


class ScriptedPlans:
    """Return one `propose_remediation_plan` call per request, in order."""

    def __init__(self, *arguments: dict[str, Any]) -> None:
        self._arguments = list(arguments)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            model=request.model,
            content="",
            tool_calls=[
                ToolCall(
                    id=f"toolu_{len(self.requests)}",
                    name=request.tools[0].name,
                    arguments=self._arguments.pop(0),
                )
            ],
            usage=LLMUsage(input_tokens=200, output_tokens=80),
            cost_usd=0.001,
        )


class InMemoryQueue:
    def __init__(self) -> None:
        self.tasks: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        self.tasks.append((task_name, dict(payload)))
        return f"task-{len(self.tasks)}"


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
def settings(migrated: Database, tmp_path: Path) -> Settings:
    warehouse_path = tmp_path / "warehouse.duckdb"
    conn = duckdb.connect(str(warehouse_path))
    try:
        conn.execute("CREATE SCHEMA raw")
        conn.execute(f"CREATE TABLE {NODE} (product_id INTEGER, name TEXT, price DOUBLE)")
        conn.execute(
            f"INSERT INTO {NODE} VALUES "
            "(1, 'mug', 9.5), (2, 'lamp', 30.0), (1, 'mug', 9.5), (2, 'lamp', 30.0), "
            "(3, 'desk', 120.0)"
        )
    finally:
        conn.close()
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "fixture-value",
            "warehouse_path": warehouse_path,
            "embeddings_provider": "hash",
            "llm_model_reasoning": "fixture-reasoning-model",
            "llm_mode": "replay",
        }
    )


def _seed_investigated_incident(sessions: sessionmaker[Session]) -> UUID:
    """An incident whose RCA accepted a duplicate-ingestion hypothesis on the products table."""
    rule = UniqueRule(
        id=f"{NODE}.product_id_unique", type="unique", column="product_id", severity="high"
    )
    hypothesis = RootCauseHypothesis(
        root_node=NODE,
        category="duplicate_ingestion",
        explanation="The products batch was loaded twice.",
        evidence=[
            EvidenceItem(
                kind="query",
                summary="Two rows per product_id.",
                query=f"SELECT product_id, count(*) FROM {NODE} GROUP BY 1",
                result_digest="dup",
            ),
            EvidenceItem(kind="lineage", summary=f"{NODE} feeds staging.stg_products."),
        ],
        confidence=0.93,
    )
    incident_id = new_id()
    with sessions.begin() as session:
        dataset = session.scalar(select(Dataset).where(Dataset.node_id == NODE))
        if dataset is None:
            dataset = Dataset(node_id=NODE, layer="raw", name=NODE.split(".")[1])
            session.add(dataset)
            session.flush()
            session.add(
                QualityRule(
                    dataset_id=dataset.id,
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
                title="Duplicate products",
                status="investigating",
                severity="high",
                candidate_root_node=NODE,
                root_cause_category="duplicate_ingestion",
                hypothesis=hypothesis.model_dump(mode="json"),
                detected_at=datetime.now(UTC),
            )
        )
    return incident_id


def _approve_with_quorum(sessions: sessionmaker[Session], plan_id: UUID) -> None:
    with sessions.begin() as session:
        approvers = session.scalars(
            select(User).where(
                User.email.in_(["approver1@datapulse.local", "approver2@datapulse.local"])
            )
        ).all()
        outcomes = [
            ApprovalService().approve(session, plan_id=plan_id, user_id=user.id, actor=user.email)
            for user in approvers
        ]
        assert outcomes[-1].ready_to_execute


def _run(settings: Settings, task: str, payload: dict[str, str]) -> dict[str, Any]:
    return asyncio.run(dispatch_task(settings, InMemoryQueue(), task, payload))


def _product_rows(settings: Settings) -> int:
    conn = duckdb.connect(str(settings.warehouse_path), read_only=True)
    try:
        row = conn.execute(f"SELECT count(*) FROM {NODE}").fetchone()
    finally:
        conn.close()
    assert row is not None
    return int(row[0])


def test_accepted_hypothesis_gets_a_dry_run_plan_that_executes_after_approval(
    api_sessions: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = _seed_investigated_incident(api_sessions)
    # The model first answers with prose (as gpt-5.4-mini did) and is asked again.
    provider = ScriptedPlans(_plan_arguments([PROSE]), _plan_arguments([DEDUPE_SQL]))
    monkeypatch.setattr(worker_remediation, "build_llm_provider", lambda _s: provider)

    proposed = _run(settings, PROPOSE_REMEDIATION_TASK, {"incident_id": str(incident_id)})

    assert proposed["proposed"] is True
    assert proposed["action"] == "sql_patch"
    assert proposed["dry_run"]["passed"] is True, proposed["dry_run"]
    assert proposed["dry_run"]["failing_checks_before"] == 1
    assert proposed["dry_run"]["failing_checks_after"] == 0
    assert proposed["dry_run"]["rows_affected"] == 2
    assert len(provider.requests) == 2
    retry_turn = provider.requests[1].messages[-1].content
    assert isinstance(retry_turn, list)
    assert retry_turn[0]["type"] == "tool_result"
    assert "statement 1" in retry_turn[0]["content"]
    assert _product_rows(settings) == 5, f"the dry-run must not touch {NODE}"

    plan_id = UUID(proposed["plan_id"])
    with api_sessions() as session:
        plan = session.get(RemediationPlan, plan_id)
        incident = session.get(Incident, incident_id)
        assert plan is not None
        assert incident is not None
        assert plan.statements == [DEDUPE_SQL]
        assert plan.dry_run is not None
        assert plan.dry_run["passed"] is True
        assert plan.requires_approvers == 2
        assert incident.status == "proposed"

    # A redelivered task reuses the plan and its dry-run instead of proposing again.
    again = _run(settings, PROPOSE_REMEDIATION_TASK, {"incident_id": str(incident_id)})
    assert again["proposed"] is False
    assert again["plan_id"] == str(plan_id)
    assert len(provider.requests) == 2

    _approve_with_quorum(api_sessions, plan_id)
    executed = _run(
        settings, EXECUTE_PLAN_TASK, {"plan_id": str(plan_id), "incident_id": str(incident_id)}
    )

    assert executed["outcome"] == "promoted"
    assert executed["incident_status"] == "resolved"
    assert _product_rows(settings) == 3
    with api_sessions() as session:
        plan = session.get(RemediationPlan, plan_id)
        incident = session.get(Incident, incident_id)
        assert plan is not None
        assert incident is not None
        assert plan.status == "executed"
        assert incident.status == "resolved"
        assert incident.resolved_at is not None
        events = session.scalars(
            select(IncidentEvent)
            .where(IncidentEvent.incident_id == incident_id)
            .order_by(IncidentEvent.created_at)
        ).all()
        assert [e.to_status for e in events if e.event_type == "incident.status_changed"] == [
            "proposed",
            "approved",
            "executing",
            "verifying",
            "resolved",
        ]
        assert any(
            e.event_type == "plan.executed" and e.payload["outcome"] == "promoted" for e in events
        )
        assert session.scalar(
            select(AuditLogEntry).where(
                AuditLogEntry.resource_id == str(plan_id),
                AuditLogEntry.action == "plan.promoted",
            )
        )

    # Redelivery after a finished execution is refused and acknowledged by the worker.
    with pytest.raises(InvalidTransitionError):
        _run(settings, EXECUTE_PLAN_TASK, {"plan_id": str(plan_id)})


def test_execution_that_fails_verification_rolls_the_incident_back(
    api_sessions: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = _seed_investigated_incident(api_sessions)
    provider = ScriptedPlans(_plan_arguments([DEDUPE_SQL]))
    monkeypatch.setattr(worker_remediation, "build_llm_provider", lambda _s: provider)
    plan_id = UUID(
        _run(settings, PROPOSE_REMEDIATION_TASK, {"incident_id": str(incident_id)})["plan_id"]
    )
    _approve_with_quorum(api_sessions, plan_id)
    # Swap in a statement that breaks the uniqueness check, so verification fails.
    with api_sessions.begin() as session:
        plan = session.get(RemediationPlan, plan_id)
        assert plan is not None
        plan.statements = [f"INSERT INTO {NODE} VALUES (3, 'desk', 120.0)"]

    executed = _run(settings, EXECUTE_PLAN_TASK, {"plan_id": str(plan_id)})

    assert executed["outcome"] == "rolled_back"
    assert executed["incident_status"] == "rolled_back"
    assert _product_rows(settings) == 5
    with api_sessions() as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "rolled_back"


def test_execution_without_quorum_is_refused_before_touching_the_incident(
    api_sessions: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = _seed_investigated_incident(api_sessions)
    monkeypatch.setattr(
        worker_remediation,
        "build_llm_provider",
        lambda _s: ScriptedPlans(_plan_arguments([DEDUPE_SQL])),
    )
    plan_id = UUID(
        _run(settings, PROPOSE_REMEDIATION_TASK, {"incident_id": str(incident_id)})["plan_id"]
    )
    with api_sessions.begin() as session:
        plan = session.get(RemediationPlan, plan_id)
        assert plan is not None
        plan.status = "approved"  # forged: no approvals recorded

    with pytest.raises(PermissionDeniedError):
        _run(settings, EXECUTE_PLAN_TASK, {"plan_id": str(plan_id)})
    with api_sessions() as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "proposed"
    assert _product_rows(settings) == 5


def test_model_that_keeps_writing_prose_escalates_the_incident(
    api_sessions: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = _seed_investigated_incident(api_sessions)
    provider = ScriptedPlans(_plan_arguments([PROSE]), _plan_arguments([PROSE]))
    monkeypatch.setattr(worker_remediation, "build_llm_provider", lambda _s: provider)

    result = _run(settings, PROPOSE_REMEDIATION_TASK, {"incident_id": str(incident_id)})

    assert result["escalated"] is True
    assert result["reason"] == "remediation_invalid_sql"
    with api_sessions() as session:
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "escalated"
        plans = session.scalars(
            select(RemediationPlan).where(RemediationPlan.incident_id == incident_id)
        ).all()
        assert plans == []


def test_model_that_names_an_unqualified_node_is_asked_again(
    api_sessions: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident_id = _seed_investigated_incident(api_sessions)
    unqualified = _plan_arguments([DEDUPE_SQL]) | {"target_nodes": [NODE, "stg_products"]}
    provider = ScriptedPlans(unqualified, _plan_arguments([DEDUPE_SQL]))
    monkeypatch.setattr(worker_remediation, "build_llm_provider", lambda _s: provider)

    result = _run(settings, PROPOSE_REMEDIATION_TASK, {"incident_id": str(incident_id)})

    assert result["proposed"] is True
    assert result["dry_run"]["passed"] is True
    retry_turn = provider.requests[1].messages[-1].content
    assert isinstance(retry_turn, list)
    assert "target_nodes.1" in retry_turn[0]["content"]
