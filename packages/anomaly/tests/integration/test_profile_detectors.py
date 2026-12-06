from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from datapulse_anomaly.detectors.robust_z import detect_robust_z
from datapulse_anomaly.detectors.schema import detect_schema_change
from datapulse_anomaly.detectors.segments import detect_segment_volume
from datapulse_core.db.tables import Dataset, PipelineRun
from datapulse_core.interfaces import ColumnSchema, TableRef
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_profiling.profiler import ColumnMetric, TableProfile, profile_table
from datapulse_profiling.repository import ProfileRepository
from datapulse_profiling.segments import segment_key

pytestmark = pytest.mark.integration


def test_detect_changes_from_persisted_schema_and_metric_history(migrated: Database) -> None:
    engine = migrated.admin_engine()
    try:
        with Session(engine) as session:
            dataset = Dataset(node_id="raw.detector_test", layer="raw", name="detector_test")
            session.add(dataset)
            session.flush()
            repository = ProfileRepository(session)
            start = datetime(2026, 1, 5, tzinfo=UTC)
            runs = []
            for tick, (null_pct, distinct) in enumerate([(0, 99), (1, 100), (2, 101), (6, 95)]):
                finished = start + timedelta(hours=tick + 1)
                run = PipelineRun(
                    dataset_id=dataset.id,
                    asset_key=dataset.node_id,
                    external_run_id=f"detector-test-{tick}",
                    status="succeeded",
                    started_at=finished - timedelta(minutes=1),
                    finished_at=finished,
                    tick=tick,
                )
                session.add(run)
                session.flush()
                columns = [ColumnSchema("customer_id", "BIGINT", True, 1)]
                if tick == 3:
                    columns.append(ColumnSchema("region", "VARCHAR", True, 2))
                repository.record_schema(run, columns)
                repository.add(
                    run,
                    TableProfile(
                        row_count=1000,
                        freshness_lag_seconds=None,
                        column_metrics=(
                            ColumnMetric("customer_id", "null_pct", null_pct),
                            ColumnMetric("customer_id", "distinct_count", distinct),
                        ),
                    ),
                )
                runs.append(run)

            session.flush()
            session.expire_all()
            schema_detection = detect_schema_change(runs[-1].details)
            assert schema_detection is not None
            assert schema_detection.kind == "schema_change"
            assert schema_detection.reference_window["baseline_run_id"] == str(runs[-2].id)

            for metric in ("null_pct", "distinct_count"):
                points = repository.series(dataset.node_id, "customer_id", metric, (None, None))
                detection = detect_robust_z(points[-1], points, column="customer_id", metric=metric)
                assert detection is not None
                assert detection.reference_window["mad"] == 1.0
                assert detection.score == pytest.approx(3.37244875098)
    finally:
        engine.dispose()


def test_detects_a_missing_country_using_persisted_sparse_counts(migrated: Database) -> None:
    table = TableRef("raw", "segment_detector_test")
    engine = migrated.admin_engine()
    try:
        with Session(engine) as session, DuckDBWarehouse() as warehouse:
            warehouse.execute("CREATE SCHEMA raw")
            warehouse.execute(
                "CREATE TABLE raw.segment_detector_test AS "
                "SELECT 'BR' AS country FROM range(6) UNION ALL SELECT 'MX' FROM range(94)"
            )
            columns = warehouse.get_schema(table)
            dataset = Dataset(node_id=table.qualified, layer=table.schema, name=table.name)
            session.add(dataset)
            session.flush()
            repository = ProfileRepository(session)
            start = datetime(2026, 1, 5, tzinfo=UTC)
            for tick in range(4):
                if tick == 3:
                    warehouse.execute("DELETE FROM raw.segment_detector_test WHERE country = 'BR'")
                finished = start + timedelta(hours=tick + 1)
                run = PipelineRun(
                    dataset_id=dataset.id,
                    asset_key=dataset.node_id,
                    external_run_id=f"segment-detector-test-{tick}",
                    status="succeeded",
                    started_at=finished - timedelta(minutes=1),
                    finished_at=finished,
                    tick=tick,
                )
                session.add(run)
                session.flush()
                repository.add(
                    run,
                    profile_table(
                        warehouse, table, columns, as_of=finished, segment_dimensions=("country",)
                    ),
                )

            totals = repository.series(table.qualified, None, "row_count", (None, None))
            country = segment_key("country", "BR")
            counts = repository.series(
                table.qualified, None, "row_count", (None, None), segment=country
            )
            assert [point.value for point in totals] == [100.0, 100.0, 100.0, 94.0]
            assert [point.tick for point in counts] == [0, 1, 2]

            detection = detect_segment_volume(totals[-1], totals, counts, segment=country)
            assert detection is not None
            assert detection.kind == "segment_volume"
            assert detection.score == 1.0
            assert detection.reference_window["segment"] == country
            assert detection.reference_window["observed"] == 0.0
    finally:
        engine.dispose()
