from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import PipelineRun, Profile
from datapulse_core.errors import NotFoundError
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.hooks import Materialization, PipelineMetadata
from datapulse_profiling.repository import ProfilePoint, ProfileRepository

pytestmark = pytest.mark.integration

START = datetime(2026, 1, 5, tzinfo=UTC)
END = START + timedelta(hours=1)
DATASET = "marts.profile_history_test"


def test_completion_persists_ordered_series_and_keeps_one_profile_on_retry(
    migrated: Database, tmp_path: Path
) -> None:
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    queue = InlineTaskQueue(require_handlers=False)
    metadata = PipelineMetadata(engine, queue, lambda: DuckDBWarehouse(path, read_only=True))
    metadata.register_datasets({DATASET: None, "raw.empty_profile_test": None})
    later = Materialization(DATASET, "later-profile", 2, START, END, "succeeded")
    earlier = replace(later, external_run_id="earlier-profile", tick=1, finished_at=START)
    failed = replace(later, external_run_id="failed-profile", tick=3, status="failed")
    try:
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("create schema marts")
            warehouse.execute(f"create table {DATASET} (amount int)")
            warehouse.execute(f"insert into {DATASET} values (10), (null)")
        later_id = metadata.complete(later)
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(f"insert into {DATASET} values (30)")
        assert metadata.complete(later) == later_id
        earlier_id = metadata.complete(earlier)
        failed_id = metadata.complete(failed)
        empty_id = metadata.complete(
            replace(
                later,
                dataset="raw.empty_profile_test",
                external_run_id="empty-profile",
                row_count=0,
            )
        )

        with Session(engine) as session:
            repository = ProfileRepository(session)
            assert repository.series(DATASET, None, "row_count", (None, None)) == [
                ProfilePoint(START, 1, 3, earlier_id),
                ProfilePoint(END, 2, 2, later_id),
            ]
            assert repository.series(DATASET, "amount", "mean", (START, END)) == [
                ProfilePoint(START, 1, 20, earlier_id)
            ]
            assert repository.series(DATASET, None, "freshness_lag_seconds", (END, None)) == [
                ProfilePoint(END, 2, None, later_id)
            ]
            assert repository.series("raw.empty_profile_test", None, "row_count", (None, None)) == [
                ProfilePoint(END, 2, 0, empty_id)
            ]
            rows = session.scalars(select(Profile).where(Profile.pipeline_run_id == later_id)).all()
            assert len(rows) == 9
            assert rows[0].dataset_id == session.get_one(PipelineRun, later_id).dataset_id
            assert session.get_one(PipelineRun, later_id).row_count == 2
            assert not repository.has_profile(failed_id)
        assert [task.payload["status"] for task in queue.enqueued] == [
            "succeeded",
            "succeeded",
            "succeeded",
            "failed",
            "succeeded",
        ]
    finally:
        engine.dispose()


def test_missing_materialization_rolls_back_before_publishing(
    migrated: Database, tmp_path: Path
) -> None:
    engine = migrated.engine_for("datapulse_pipeline")
    queue = InlineTaskQueue(require_handlers=False)
    metadata = PipelineMetadata(engine, queue, DuckDBWarehouse)
    dataset = "marts.missing_profile_test"
    metadata.register_datasets({dataset: None})
    outcome = Materialization(dataset, "missing-profile", None, START, END, "succeeded")
    try:
        with pytest.raises(NotFoundError):
            metadata.complete(outcome)
        with Session(engine) as session:
            assert (
                session.scalar(
                    select(PipelineRun.id).where(
                        PipelineRun.external_run_id == outcome.external_run_id
                    )
                )
                is None
            )
        assert not queue.enqueued
    finally:
        engine.dispose()
