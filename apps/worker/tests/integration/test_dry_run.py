"""Integration test for persisting DryRunSummary on RemediationPlan."""

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.db.tables import Dataset, Incident, QualityRule, RemediationPlan
from datapulse_core.ids import new_id
from datapulse_core.models import DryRunSummary
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_executor.dry_run import dry_run_plan
from datapulse_quality.schema import RangeRule

pytestmark = pytest.mark.integration


@pytest.fixture
def sessions(migrated: Database) -> Generator[sessionmaker[Session]]:
    engine = migrated.engine_for("datapulse_api")
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_dry_run_plan_evaluates_db_rules_and_persists_summary(
    sessions: sessionmaker[Session], tmp_path: Path
) -> None:
    dataset_name = f"daily_rev_{new_id().hex[-8:]}"
    node_id = f"marts.{dataset_name}"
    wh = DuckDBWarehouse(tmp_path / "dry_run.duckdb")
    try:
        wh.execute("CREATE SCHEMA IF NOT EXISTS marts")
        wh.execute("CREATE SCHEMA IF NOT EXISTS sandbox")
        wh.execute(f"CREATE TABLE {node_id} (day DATE, revenue DOUBLE)")
        wh.execute(f"INSERT INTO {node_id} VALUES ('2026-12-01', 10000.0), ('2026-12-02', 20000.0)")
        before_prod = wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows

        rule = RangeRule(
            id=f"{node_id}.revenue_range",
            type="range",
            column="revenue",
            min=0,
            max=500,
            severity="high",
        )
        plan_id = new_id()
        with sessions.begin() as session:
            ds = Dataset(node_id=node_id, layer="marts", name=dataset_name)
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
                    statements=[f"UPDATE {node_id} SET revenue = revenue / 100"],
                    rollback=[f"UPDATE {node_id} SET revenue = revenue * 100"],
                    risk="high",
                    requires_approvers=2,
                    rationale="Divide scaled revenue by 100.",
                    status="proposed",
                )
            )

        summary = dry_run_plan(sessions, wh, plan_id)
        assert summary.passed is True
        assert summary.rows_affected == 2
        assert summary.failing_checks_before == 1
        assert summary.failing_checks_after == 0
        assert wh.query(f"SELECT * FROM {node_id} ORDER BY day").rows == before_prod

        with sessions() as session:
            persisted = session.get(RemediationPlan, plan_id)
            assert persisted is not None
            assert persisted.dry_run is not None
            loaded = DryRunSummary.model_validate(persisted.dry_run)
            assert loaded == summary
    finally:
        wh.close()
