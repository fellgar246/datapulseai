from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from datapulse_core.db.tables import CheckResult, PipelineRun, QualityRule
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.hooks import Materialization, PipelineMetadata
from datapulse_quality.runner import QualityRunner
from datapulse_quality.schema import NotNullRule, RowCountRule, Rule, RuleSet

pytestmark = pytest.mark.integration

DATASET = "staging.quality_runner_test"
START = datetime(2026, 1, 5, tzinfo=UTC)
FIRST = Materialization(DATASET, "quality-first", 1, START, START + timedelta(hours=1), "succeeded")
REQUIRED = NotNullRule(id="runner_required", type="not_null", column="customer_id", severity="high")


def _runner(*rules: Rule) -> QualityRunner:
    return QualityRunner([RuleSet(dataset=DATASET, rules=list(rules))])


class _BlockedCheckQueue(InlineTaskQueue):
    available = False

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        if task_name == "check.failed" and not self.available:
            raise DependencyUnavailableError("check event unavailable")
        return await super().enqueue(task_name, payload)


def test_rules_persist_failures_passes_and_errors_and_relay_committed_events(
    migrated: Database, tmp_path: Path
) -> None:
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    queue = _BlockedCheckQueue(require_handlers=False)
    error = NotNullRule(id="runner_missing_column", type="not_null", column="missing")
    passing = RowCountRule(id="runner_nonempty", type="row_count", min=1)

    def warehouse_connection() -> DuckDBWarehouse:
        return DuckDBWarehouse(path, read_only=True)

    metadata = PipelineMetadata(
        engine, queue, warehouse_connection, _runner(error, REQUIRED, passing)
    )
    try:
        metadata.register_datasets({DATASET: None})
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("CREATE SCHEMA staging")
            warehouse.execute(
                f"CREATE TABLE {DATASET} (customer_id INT, day DATE, amount DECIMAL(8, 2))"
            )
            warehouse.execute(
                f"INSERT INTO {DATASET} SELECT NULL, DATE '2026-01-05', 4.20 FROM range(25)"
            )
        run_id = metadata.complete(FIRST)

        with Session(engine) as session:
            saved = {
                key: check
                for check, key in session.execute(
                    select(CheckResult, QualityRule.rule_key)
                    .join(QualityRule)
                    .where(CheckResult.pipeline_run_id == run_id)
                )
            }
            assert {key: item.status for key, item in saved.items()} == {
                error.id: "error",
                REQUIRED.id: "failed",
                passing.id: "passed",
            }
            assert saved[error.id].message == "WarehouseError"
            assert saved[error.id].observed_value is None
            failed = saved[REQUIRED.id]
            assert failed.observed_value == 25
            assert failed.threshold == {"max_failing_rows": 0}
            assert failed.severity == "high"
            assert (
                failed.failing_rows
                == [{"customer_id": None, "day": "2026-01-05", "amount": "4.20"}] * 20
            )
            assert saved[passing.id].observed_value == 25
            assert saved[passing.id].threshold == {"min": 1}
            assert saved[passing.id].failing_rows == []
            assert session.get_one(PipelineRun, run_id).completion_pending
            event = {
                "check_result_id": str(failed.id),
                "rule_id": str(failed.rule_id),
                "dataset": DATASET,
                "severity": "high",
            }
        assert [task.name for task in queue.enqueued] == ["pipeline_run.completed"]

        queue.available = True
        recovered = PipelineMetadata(
            engine, queue, warehouse_connection, _runner(error, REQUIRED, passing)
        )
        recovered.publish_pending()
        assert [task.name for task in queue.enqueued] == ["pipeline_run.completed", "check.failed"]
        assert queue.enqueued[-1].payload == event
        assert recovered.complete(FIRST) == run_id
        assert [task.name for task in queue.enqueued].count("check.failed") == 1
        with Session(engine) as session:
            assert (
                len(
                    session.scalars(
                        select(CheckResult).where(CheckResult.pipeline_run_id == run_id)
                    ).all()
                )
                == 3
            )
            run = session.get_one(PipelineRun, run_id)
            assert not run.completion_pending
            assert "pending_check_failures" not in run.details
    finally:
        engine.dispose()


def test_yaml_rule_versions_reuse_unchanged_definitions_and_keep_disabling(
    migrated: Database, tmp_path: Path
) -> None:
    dataset = "staging.quality_version_test"
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    api_engine = migrated.engine_for("datapulse_api")
    queue = InlineTaskQueue(require_handlers=False)

    def metadata_for(rule: Rule) -> PipelineMetadata:
        return PipelineMetadata(
            engine,
            queue,
            lambda: DuckDBWarehouse(path, read_only=True),
            QualityRunner([RuleSet(dataset=dataset, rules=[rule])]),
        )

    initial = RowCountRule(id="runner_version", type="row_count", min=1)
    metadata = metadata_for(initial)
    try:
        metadata.register_datasets({dataset: None})
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("CREATE SCHEMA staging")
            warehouse.execute(f"CREATE TABLE {dataset} AS SELECT 1 AS id")
        first = replace(FIRST, dataset=dataset, external_run_id="version-first")
        metadata.complete(first)
        metadata.complete(replace(first, external_run_id="version-same"))
        with Session(api_engine) as session, session.begin():
            session.execute(
                update(QualityRule)
                .where(QualityRule.rule_key == initial.id)
                .values(is_enabled=False)
            )
        updated = metadata_for(initial.model_copy(update={"min": 2, "severity": "high"}))
        run_id = updated.complete(replace(first, external_run_id="version-changed"))

        with Session(engine) as session:
            versions = session.scalars(
                select(QualityRule)
                .where(QualityRule.rule_key == initial.id)
                .order_by(QualityRule.version)
            ).all()
            assert [(rule.version, rule.origin, rule.severity) for rule in versions] == [
                (1, "yaml", "medium"),
                (2, "yaml", "high"),
            ]
            assert versions[1].definition["min"] == 2
            assert not versions[1].is_enabled
            assert (
                session.scalar(select(CheckResult).where(CheckResult.pipeline_run_id == run_id))
                is None
            )
            assert (
                len(
                    session.scalars(
                        select(CheckResult).where(CheckResult.rule_id == versions[0].id)
                    ).all()
                )
                == 2
            )
    finally:
        api_engine.dispose()
        engine.dispose()


@pytest.mark.unit
def test_contract_rule_ids_are_reserved() -> None:
    with pytest.raises(ConfigurationError, match="reserved for ingestion contracts"):
        _runner(REQUIRED.model_copy(update={"id": f"{DATASET}.contract"}))
