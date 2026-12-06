from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Dataset, PipelineRun, Profile
from datapulse_core.errors import NotFoundError
from datapulse_core.interfaces import ColumnSchema, TableRef
from datapulse_core.schema import schema_hash
from datapulse_core.testing import InlineTaskQueue
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_dagster_shopflow.hooks import Materialization, PipelineMetadata
from datapulse_profiling.repository import ProfilePoint, ProfileRepository
from datapulse_profiling.schema_diff import SchemaChange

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
            assert "schema_baseline_run_id" not in session.get_one(PipelineRun, earlier_id).details
            assert session.get_one(PipelineRun, empty_id).schema_hash is None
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


def test_completion_persists_schema_diffs_and_keeps_the_original_observation_on_retry(
    migrated: Database, tmp_path: Path
) -> None:
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    queue = InlineTaskQueue(require_handlers=False)
    metadata = PipelineMetadata(engine, queue, lambda: DuckDBWarehouse(path, read_only=True))
    table = TableRef("raw", "schema_history_test")
    dataset = table.qualified
    first = Materialization(dataset, "first-schema", 1, START, END, "succeeded", row_count=0)
    failed = replace(
        first,
        external_run_id="failed-schema",
        finished_at=END + timedelta(minutes=1),
        status="failed",
    )
    changed = replace(first, external_run_id="changed-schema", finished_at=END + timedelta(hours=1))
    repeated = replace(first, external_run_id="same-schema", finished_at=END + timedelta(hours=2))
    try:
        metadata.register_datasets({dataset: None})
        with Session(engine) as session, session.begin():
            dataset_id = session.scalars(select(Dataset.id).where(Dataset.node_id == dataset)).one()
            session.add(
                PipelineRun(
                    dataset_id=dataset_id,
                    asset_key="raw/schema_history_test",
                    external_run_id="legacy-schema",
                    status="succeeded",
                    started_at=START,
                    finished_at=START,
                    schema_hash="legacy-batch-hash",
                )
            )
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("create schema raw")
            warehouse.execute(f"create table {dataset} (amount int, units int, retired bool)")
            initial_columns = warehouse.get_schema(table)
        first_id = metadata.complete(first)
        failed_id = metadata.complete(failed)
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(f"alter table {dataset} rename amount to total")
            warehouse.execute(f"alter table {dataset} alter units type bigint")
            warehouse.execute(f"alter table {dataset} drop retired")
            warehouse.execute(f"alter table {dataset} add country varchar")
            changed_columns = warehouse.get_schema(table)
        changed_id = metadata.complete(changed)
        repeated_id = metadata.complete(repeated)
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(f"alter table {dataset} add age int")
        assert metadata.complete(changed) == changed_id

        with Session(engine) as session:
            first_run = session.get_one(PipelineRun, first_id)
            failed_run = session.get_one(PipelineRun, failed_id)
            changed_run = session.get_one(PipelineRun, changed_id)
            repeated_run = session.get_one(PipelineRun, repeated_id)
            assert first_run.details["schema_snapshot"] == [
                asdict(column) for column in initial_columns
            ]
            assert first_run.details["schema_diff"] == []
            assert "schema_baseline_run_id" not in first_run.details
            assert first_run.schema_hash == schema_hash(
                (column.name, column.data_type) for column in initial_columns
            )
            assert failed_run.schema_hash is None
            assert failed_run.details == {}
            assert changed_run.schema_hash == schema_hash(
                (column.name, column.data_type) for column in changed_columns
            )
            assert changed_run.details["schema_snapshot"] == [
                asdict(column) for column in changed_columns
            ]
            assert changed_run.details["schema_baseline_run_id"] == str(first_id)
            assert changed_run.details["schema_diff"] == [
                asdict(SchemaChange("probable_rename", initial_columns[0], changed_columns[0])),
                asdict(SchemaChange("type_changed", initial_columns[1], changed_columns[1])),
                asdict(SchemaChange("removed", initial_columns[2], None)),
                asdict(SchemaChange("added", None, ColumnSchema("country", "VARCHAR", True, 3))),
            ]
            assert repeated_run.details["schema_baseline_run_id"] == str(changed_id)
            assert repeated_run.details["schema_diff"] == []
            assert repeated_run.schema_hash == changed_run.schema_hash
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


def test_completion_persists_segment_series_and_honors_dataset_dimensions(
    migrated: Database, tmp_path: Path
) -> None:
    path = tmp_path / "warehouse.duckdb"
    engine = migrated.engine_for("datapulse_pipeline")
    api_engine = migrated.engine_for("datapulse_api")
    queue = InlineTaskQueue(require_handlers=False)
    metadata = PipelineMetadata(engine, queue, lambda: DuckDBWarehouse(path, read_only=True))
    dataset = "staging.segment_series_test"
    first = Materialization(dataset, "first-segments", 1, START, END, "succeeded")
    second = replace(
        first, external_run_id="second-segments", tick=2, finished_at=END + timedelta(hours=1)
    )
    third = replace(
        second, external_run_id="third-segments", tick=3, finished_at=END + timedelta(hours=2)
    )
    try:
        metadata.register_datasets({dataset: None})
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute("create schema staging")
            warehouse.execute(
                f"create table {dataset} (country varchar, channel varchar, region varchar)"
            )
            warehouse.execute(
                f"""insert into {dataset} values
                    ('MX', 'web', 'east'), ('MX', 'store', 'east'),
                    ('US', 'web', 'west'), (null, 'web', null)
                """
            )
        first_id = metadata.complete(first)
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(f"delete from {dataset} where country = 'MX'")
            warehouse.execute(f"insert into {dataset} values ('US', 'web', 'west')")
        second_id = metadata.complete(second)

        with Session(api_engine) as session, session.begin():
            session.execute(
                update(Dataset)
                .where(Dataset.node_id == dataset)
                .values(settings={"segment_dimensions": ["region", "missing"]})
            )
        third_id = metadata.complete(third)
        with DuckDBWarehouse(path) as warehouse:
            warehouse.execute(f"insert into {dataset} values ('US', 'web', 'west')")
        assert metadata.complete(third) == third_id

        with Session(engine) as session:
            repository = ProfileRepository(session)
            window = (None, None)
            assert repository.series(dataset, None, "row_count", window) == [
                ProfilePoint(first.finished_at, 1, 4, first_id),
                ProfilePoint(second.finished_at, 2, 3, second_id),
                ProfilePoint(third.finished_at, 3, 3, third_id),
            ]
            assert repository.series(dataset, None, "row_count", window, segment="country=US") == [
                ProfilePoint(first.finished_at, 1, 1, first_id),
                ProfilePoint(second.finished_at, 2, 2, second_id),
            ]
            assert repository.series(dataset, None, "row_count", window, segment="country=MX") == [
                ProfilePoint(first.finished_at, 1, 2, first_id),
            ]
            assert repository.series(dataset, None, "row_count", window, segment="channel=web") == [
                ProfilePoint(first.finished_at, 1, 3, first_id),
                ProfilePoint(second.finished_at, 2, 3, second_id),
            ]
            assert repository.series(dataset, None, "row_count", window, segment="region=west") == [
                ProfilePoint(third.finished_at, 3, 2, third_id),
            ]
            assert repository.series(
                dataset, None, "row_count", window, segment="region=<null>"
            ) == [
                ProfilePoint(third.finished_at, 3, 1, third_id),
            ]
    finally:
        api_engine.dispose()
        engine.dispose()
