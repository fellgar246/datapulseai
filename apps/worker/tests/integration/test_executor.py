"""Integration tests for PlanExecutor under the least-privilege `datapulse_executor` role."""

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from scripts.seed_users import seed_demo_users
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.approvals import ApprovalService
from datapulse_core.db.tables import (
    AuditLogEntry,
    Dataset,
    Incident,
    QualityRule,
    RemediationPlan,
    User,
)
from datapulse_core.errors import PermissionDeniedError
from datapulse_core.ids import new_id
from datapulse_core.models import DomainEvent
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_executor import PlanExecutor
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
def executor_sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
    engine = migrated.engine_for("datapulse_executor")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed_plan_and_warehouse(
    api_sessions: sessionmaker[Session],
    wh_path: Path,
    *,
    statement_divisor: int,
    approvers_to_record: int,
    force_approved_status: bool = False,
) -> tuple[UUID, str, DuckDBWarehouse]:
    table_name = f"exec_rev_{new_id().hex[-8:]}"
    node_id = f"marts.{table_name}"
    wh = DuckDBWarehouse(wh_path)
    wh.execute("CREATE SCHEMA IF NOT EXISTS marts")
    wh.execute("CREATE SCHEMA IF NOT EXISTS sandbox")
    wh.execute(f"CREATE TABLE {node_id} (day DATE, revenue DOUBLE)")
    wh.execute(f"INSERT INTO {node_id} VALUES ('2026-12-01', 10000.0), ('2026-12-02', 20000.0)")

    rule = RangeRule(
        id=f"{node_id}.revenue_range",
        type="range",
        column="revenue",
        min=0,
        max=500,
        severity="high",
    )
    plan_id = new_id()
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
        inc = Incident(
            title="Revenue scaled 100x",
            status="proposed",
            severity="high",
            candidate_root_node=node_id,
            detected_at=datetime.now(UTC),
        )
        session.add(inc)
        session.flush()
        session.add(
            RemediationPlan(
                id=plan_id,
                incident_id=inc.id,
                action="sql_patch",
                target_nodes=[node_id],
                statements=[f"UPDATE {node_id} SET revenue = revenue / {statement_divisor}"],
                rollback=[f"UPDATE {node_id} SET revenue = revenue * {statement_divisor}"],
                risk="high",
                requires_approvers=2,
                rationale="Divide scaled revenue.",
                status="proposed",
            )
        )
        session.flush()

        approver_users = list(
            session.scalars(
                select(User).where(
                    User.email.in_(["approver1@datapulse.local", "approver2@datapulse.local"])
                )
            )
        )
        service = ApprovalService()
        for user in approver_users[:approvers_to_record]:
            service.approve(session, plan_id=plan_id, user_id=user.id, actor=user.email)

        if force_approved_status:
            plan = session.get(RemediationPlan, plan_id)
            assert plan is not None
            plan.status = "approved"

    return plan_id, node_id, wh


def test_executor_rejects_unapproved_or_underapproved_plans_even_directly(
    api_sessions: sessionmaker[Session],
    executor_sessions: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    # 0 approvals -> rejected.
    plan_zero, node_zero, wh_zero = _seed_plan_and_warehouse(
        api_sessions, tmp_path / "zero.duckdb", statement_divisor=100, approvers_to_record=0
    )
    try:
        before = wh_zero.query(f"SELECT * FROM {node_zero} ORDER BY day").rows
        events: list[DomainEvent] = []
        executor = PlanExecutor(executor_sessions, wh_zero, on_event=events.append)
        with pytest.raises(PermissionDeniedError, match="approvals"):
            executor.execute(plan_zero)
        assert wh_zero.query(f"SELECT * FROM {node_zero} ORDER BY day").rows == before
        assert events == []
    finally:
        wh_zero.close()

    # Only 1 approval for a high-risk plan (even if status tampered to 'approved') -> rejected.
    plan_one, node_one, wh_one = _seed_plan_and_warehouse(
        api_sessions,
        tmp_path / "one.duckdb",
        statement_divisor=100,
        approvers_to_record=1,
        force_approved_status=True,
    )
    try:
        before = wh_one.query(f"SELECT * FROM {node_one} ORDER BY day").rows
        executor = PlanExecutor(executor_sessions, wh_one)
        with pytest.raises(PermissionDeniedError, match="approvals"):
            executor.execute(plan_one)
        assert wh_one.query(f"SELECT * FROM {node_one} ORDER BY day").rows == before
    finally:
        wh_one.close()


def test_executor_promotes_approved_plan_when_verification_passes(
    api_sessions: sessionmaker[Session],
    executor_sessions: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    plan_id, node_id, wh = _seed_plan_and_warehouse(
        api_sessions, tmp_path / "promote.duckdb", statement_divisor=100, approvers_to_record=2
    )
    try:
        events: list[DomainEvent] = []
        executor = PlanExecutor(executor_sessions, wh, on_event=events.append)

        result = executor.execute(plan_id)

        assert result.outcome == "promoted"
        assert result.failing_checks_after == 0
        assert result.error is None
        assert wh.query(f"SELECT revenue FROM {node_id} ORDER BY day").rows == ((100.0,), (200.0,))
        assert len(events) == 1
        assert events[0].name == "plan.executed"
        assert events[0].payload == {"plan_id": str(plan_id), "outcome": "promoted"}

        with api_sessions() as session:
            plan = session.get(RemediationPlan, plan_id)
            assert plan is not None
            assert plan.status == "executed"
            assert plan.executed_at is not None

            audit = session.scalar(
                select(AuditLogEntry).where(
                    AuditLogEntry.resource_id == str(plan_id),
                    AuditLogEntry.action == "plan.promoted",
                )
            )
            assert audit is not None
            assert audit.actor == "executor"
    finally:
        wh.close()


def test_executor_rolls_back_to_exact_original_data_when_checks_fail(
    api_sessions: sessionmaker[Session],
    executor_sessions: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    plan_id, node_id, wh = _seed_plan_and_warehouse(
        api_sessions, tmp_path / "rollback.duckdb", statement_divisor=2, approvers_to_record=2
    )
    try:
        before_rows = wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows
        events: list[DomainEvent] = []
        executor = PlanExecutor(executor_sessions, wh, on_event=events.append)

        result = executor.execute(plan_id)

        assert result.outcome == "rolled_back"
        assert result.failing_checks_after == 1
        # Exact equality test: data is restored identically to pre-execution state.
        after_rows = wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows
        assert after_rows == before_rows
        assert len(events) == 1
        assert events[0].name == "plan.executed"
        assert events[0].payload == {"plan_id": str(plan_id), "outcome": "rolled_back"}

        with api_sessions() as session:
            plan = session.get(RemediationPlan, plan_id)
            assert plan is not None
            assert plan.status == "rolled_back"
            assert plan.executed_at is None

            audit = session.scalar(
                select(AuditLogEntry).where(
                    AuditLogEntry.resource_id == str(plan_id),
                    AuditLogEntry.action == "plan.rolled_back",
                )
            )
            assert audit is not None
            assert audit.actor == "executor"
    finally:
        wh.close()
