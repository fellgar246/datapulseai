from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from datapulse_anomaly.detectors.robust_z import detect_robust_z
from datapulse_anomaly.detectors.schema import detect_schema_change
from datapulse_core.db.tables import Dataset, PipelineRun
from datapulse_core.interfaces import ColumnSchema
from datapulse_core.testing.postgres import Database
from datapulse_profiling.profiler import ColumnMetric, TableProfile
from datapulse_profiling.repository import ProfileRepository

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
