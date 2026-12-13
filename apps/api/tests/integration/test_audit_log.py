"""Integration tests for the append-only `audit_log` trigger and `/api/v1/audit-log`."""

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from scripts.seed_users import seed_demo_users
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from datapulse_api.main import create_app
from datapulse_core.approvals import ApprovalService
from datapulse_core.audit import record_audit
from datapulse_core.db.tables import Incident, RemediationPlan, User
from datapulse_core.ids import new_id
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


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


def test_audit_log_blocks_update_delete_and_truncate_for_all_roles(
    migrated: Database, api_engine: Engine
) -> None:
    entry_id: UUID
    with Session(api_engine) as session, session.begin():
        entry = record_audit(
            session,
            actor="admin@datapulse.local",
            action="rule.updated",
            resource_type="quality_rule",
            resource_id="marts.daily_revenue.range",
            details={"changed": "max"},
        )
        session.flush()
        entry_id = entry.id

    # Check every database role, including the superuser (`admin_engine`).
    engines = [
        ("admin", migrated.admin_engine()),
        ("datapulse_api", migrated.engine_for("datapulse_api")),
        ("datapulse_executor", migrated.engine_for("datapulse_executor")),
        ("datapulse_agent", migrated.engine_for("datapulse_agent")),
        ("datapulse_pipeline", migrated.engine_for("datapulse_pipeline")),
    ]
    try:
        for role_name, engine in engines:
            with engine.connect() as conn:
                with pytest.raises(DBAPIError):
                    conn.execute(
                        text("UPDATE audit_log SET action = 'tampered' WHERE id = :id"),
                        {"id": entry_id},
                    )
                conn.rollback()

                with pytest.raises(DBAPIError):
                    conn.execute(
                        text("DELETE FROM audit_log WHERE id = :id"),
                        {"id": entry_id},
                    )
                conn.rollback()

            if role_name == "admin":
                with engine.connect() as conn:
                    with pytest.raises(DBAPIError):
                        conn.execute(text("TRUNCATE TABLE audit_log"))
                    conn.rollback()
    finally:
        for _, engine in engines:
            engine.dispose()


def test_audit_log_records_approvals_rejections_and_enforces_admin_read_access(
    migrated: Database, api_engine: Engine
) -> None:
    plan_id = new_id()
    with Session(api_engine) as session, session.begin():
        approver = session.query(User).filter(User.email == "approver1@datapulse.local").one()
        inc = Incident(
            title="Late payments",
            status="proposed",
            severity="low",
            candidate_root_node="staging.stg_payments",
            detected_at=datetime.now(UTC),
        )
        session.add(inc)
        session.flush()
        session.add(
            RemediationPlan(
                id=plan_id,
                incident_id=inc.id,
                action="notify_owner",
                target_nodes=["staging.stg_payments"],
                statements=["NOTIFY payments-team"],
                rollback=["CLOSE ticket"],
                risk="low",
                requires_approvers=1,
                rationale="Notify owner.",
                status="proposed",
            )
        )
        session.flush()
        ApprovalService().approve(
            session,
            plan_id=plan_id,
            user_id=approver.id,
            actor=approver.email,
            comment="Approved.",
        )

    with TestClient(create_app(_settings_for(migrated), health_checks=[])) as client:
        approver_h = _login(client, "approver1@datapulse.local", "approver1-demo-pass")
        admin_h = _login(client, "admin@datapulse.local", "admin-demo-pass")

        assert client.get("/api/v1/audit-log").status_code == 401
        assert client.get("/api/v1/audit-log", headers=approver_h).status_code == 403

        resp = client.get(
            "/api/v1/audit-log",
            headers=admin_h,
            params={"resource_id": str(plan_id)},
        )
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert len(items) == 1
        assert items[0]["action"] == "plan.approved"
        assert items[0]["actor"] == "approver1@datapulse.local"
        assert items[0]["resource_type"] == "remediation_plan"
