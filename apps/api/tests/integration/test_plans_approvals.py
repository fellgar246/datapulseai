"""Integration tests for remediation plan approval quorum, rejection, and RBAC."""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from scripts.seed_users import seed_demo_users
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_api.main import create_app
from datapulse_core.approvals import ApprovalService
from datapulse_core.db.tables import Approval, DomainEventRecord, Incident, RemediationPlan
from datapulse_core.ids import new_id
from datapulse_core.queue.arq import EXECUTE_PLAN_TASK
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


class RecordingQueue:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        task_id = f"task-{len(self.enqueued) + 1}"
        self.enqueued.append((task_name, dict(payload)))
        return task_id


def _settings_for(migrated: Database) -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "integration-jwt-secret",
        }
    )


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        with Session(engine) as session:
            seed_demo_users(session)
            session.commit()
        yield engine
    finally:
        engine.dispose()


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/token", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_proposed_plan(
    engine: Engine,
    *,
    risk: str = "high",
    requires_approvers: int = 2,
) -> tuple[UUID, UUID]:
    incident_id = new_id()
    plan_id = new_id()
    with Session(engine) as session, session.begin():
        session.add(
            Incident(
                id=incident_id,
                title="Revenue spike detected",
                status="proposed",
                severity="high" if risk == "high" else "medium",
                candidate_root_node="marts.daily_revenue",
                detected_at=datetime.now(UTC),
            )
        )
        session.flush()
        session.add(
            RemediationPlan(
                id=plan_id,
                incident_id=incident_id,
                action="sql_patch" if risk == "high" else "notify_owner",
                target_nodes=["marts.daily_revenue"],
                statements=["UPDATE marts.daily_revenue SET revenue = revenue / 100"],
                rollback=["UPDATE marts.daily_revenue SET revenue = revenue * 100"],
                risk=risk,
                requires_approvers=requires_approvers,
                rationale="Fix revenue scaling shift.",
                status="proposed",
            )
        )
    return incident_id, plan_id


def test_high_risk_plan_requires_two_distinct_approvers_and_rejects_duplicate_vote(
    migrated: Database, api_engine: Engine
) -> None:
    incident_id, plan_id = _seed_proposed_plan(api_engine, risk="high", requires_approvers=2)
    queue = RecordingQueue()

    with TestClient(create_app(_settings_for(migrated), health_checks=[], task_queue=queue)) as c:
        viewer_h = _login(c, "viewer@datapulse.local", "viewer-demo-pass")
        eng_h = _login(c, "engineer@datapulse.local", "engineer-demo-pass")
        app1_h = _login(c, "approver1@datapulse.local", "approver1-demo-pass")
        app2_h = _login(c, "approver2@datapulse.local", "approver2-demo-pass")

        # RBAC: viewer and engineer cannot approve.
        assert c.post(f"/api/v1/plans/{plan_id}/approve").status_code == 401
        assert c.post(f"/api/v1/plans/{plan_id}/approve", headers=viewer_h).status_code == 403
        assert c.post(f"/api/v1/plans/{plan_id}/approve", headers=eng_h).status_code == 403

        # 1st approval: recorded, but quorum not yet met -> stays proposed, nothing enqueued.
        first = c.post(
            f"/api/v1/plans/{plan_id}/approve",
            headers=app1_h,
            json={"comment": "Dry-run looks good."},
        )
        assert first.status_code == 200
        body1 = first.json()
        assert body1["plan_status"] == "proposed"
        assert body1["incident_status"] == "proposed"
        assert body1["approvals_count"] == 1
        assert body1["requires_approvers"] == 2
        assert body1["ready_to_execute"] is False
        assert body1["execution_task_id"] is None
        assert queue.enqueued == []

        # Duplicate vote by approver1 -> 409 Conflict.
        dup = c.post(f"/api/v1/plans/{plan_id}/approve", headers=app1_h)
        assert dup.status_code == 409
        assert queue.enqueued == []

        # 2nd approval by distinct approver2 -> approved + execution enqueued!
        second = c.post(
            f"/api/v1/plans/{plan_id}/approve",
            headers=app2_h,
            json={"comment": "Second sign-off."},
        )
        assert second.status_code == 200
        body2 = second.json()
        assert body2["plan_status"] == "approved"
        assert body2["incident_status"] == "approved"
        assert body2["approvals_count"] == 2
        assert body2["ready_to_execute"] is True
        assert body2["execution_task_id"] == "task-1"
        assert queue.enqueued == [
            (EXECUTE_PLAN_TASK, {"plan_id": str(plan_id), "incident_id": str(incident_id)})
        ]

        # Viewer can inspect plan detail with both approvals.
        detail = c.get(f"/api/v1/plans/{plan_id}", headers=viewer_h)
        assert detail.status_code == 200
        assert len(detail.json()["approvals"]) == 2

    with Session(api_engine) as session:
        assert ApprovalService().has_sufficient_approvals(session, plan_id) is True
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "approved"


def test_low_risk_plan_approves_and_enqueues_on_single_vote(
    migrated: Database, api_engine: Engine
) -> None:
    incident_id, plan_id = _seed_proposed_plan(api_engine, risk="low", requires_approvers=1)
    queue = RecordingQueue()

    with TestClient(create_app(_settings_for(migrated), health_checks=[], task_queue=queue)) as c:
        app1_h = _login(c, "approver1@datapulse.local", "approver1-demo-pass")
        resp = c.post(f"/api/v1/plans/{plan_id}/approve", headers=app1_h)
        assert resp.status_code == 200
        body = resp.json()
        assert body["plan_status"] == "approved"
        assert body["incident_status"] == "approved"
        assert body["ready_to_execute"] is True
        assert len(queue.enqueued) == 1
        assert queue.enqueued[0][0] == EXECUTE_PLAN_TASK
        assert queue.enqueued[0][1]["incident_id"] == str(incident_id)


def test_rejection_requires_comment_and_transitions_incident_to_rejected(
    migrated: Database, api_engine: Engine
) -> None:
    incident_id, plan_id = _seed_proposed_plan(api_engine, risk="high", requires_approvers=2)
    queue = RecordingQueue()

    with TestClient(create_app(_settings_for(migrated), health_checks=[], task_queue=queue)) as c:
        app1_h = _login(c, "approver1@datapulse.local", "approver1-demo-pass")

        # Missing or whitespace comment -> 422.
        assert c.post(f"/api/v1/plans/{plan_id}/reject", headers=app1_h, json={}).status_code == 422
        assert (
            c.post(
                f"/api/v1/plans/{plan_id}/reject", headers=app1_h, json={"comment": "   "}
            ).status_code
            == 422
        )

        # Valid rejection -> 200, status rejected, nothing enqueued.
        resp = c.post(
            f"/api/v1/plans/{plan_id}/reject",
            headers=app1_h,
            json={"comment": "Restrict patch to MX partition only."},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["plan_status"] == "rejected"
        assert body["incident_status"] == "rejected"
        assert body["ready_to_execute"] is False
        assert queue.enqueued == []

    with Session(api_engine) as session:
        assert ApprovalService().has_sufficient_approvals(session, plan_id) is False
        approval = session.scalar(select(Approval).where(Approval.plan_id == plan_id))
        assert approval is not None
        assert approval.decision == "request_changes"
        assert approval.comment == "Restrict patch to MX partition only."
        incident = session.get(Incident, incident_id)
        assert incident is not None
        assert incident.status == "rejected"
        domain_events = list(
            session.scalars(
                select(DomainEventRecord).where(DomainEventRecord.name == "plan.rejected")
            )
        )
        assert any(ev.payload.get("plan_id") == str(plan_id) for ev in domain_events)
