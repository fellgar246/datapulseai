from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from datapulse_core.interfaces import TableRef, Warehouse
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_profiling.profiler import TableProfile, profile_table, sample_numeric_columns

pytestmark = pytest.mark.unit

AS_OF = datetime(2026, 1, 5, 3, tzinfo=UTC)
TABLE = TableRef("raw", "orders")


def _metrics(profile: TableProfile, column: str) -> dict[str, float | None]:
    return {item.metric: item.value for item in profile.column_metrics if item.column == column}


def test_profile_uses_one_aggregation_for_all_columns(tmp_path: Path) -> None:
    with DuckDBWarehouse(tmp_path / "raw.duckdb") as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute(
            """create table raw.raw.orders (
                   \"order amount\" decimal(18, 2), \"co\"\"untry\" varchar,
                   updated_at timestamptz, created_at timestamp, scores decimal(18, 2)[]
               )"""
        )
        warehouse.execute(
            """insert into raw.raw.orders values
                   (10, 'MX', '2026-01-04T21:00:00-06:00', '2026-01-05T02:00:00', [1]),
                   (20, 'MX', '2026-01-05T02:30:00Z', null, null),
                   (30, 'US', '2026-01-05T02:00:00Z', null, [1, 2]),
                   (null, null, null, null, null)"""
        )
        columns = warehouse.get_schema(TABLE)
        monitored = Mock(spec=Warehouse, wraps=warehouse)
        profile = profile_table(monitored, TABLE, columns, as_of=AS_OF + timedelta(hours=1))
        monitored.query.assert_called_once()

    assert profile.row_count == 4
    assert profile.freshness_lag_seconds == 3600
    assert _metrics(profile, "order amount") == {
        "null_pct": 25,
        "distinct_count": 3,
        "min": 10,
        "max": 30,
        "mean": 20,
        "p50": 20,
        "p95": 29,
    }
    assert _metrics(profile, 'co"untry') == {"null_pct": 25, "distinct_count": 2}
    assert _metrics(profile, "scores") == {"null_pct": 50, "distinct_count": 2}


def test_empty_and_all_null_columns() -> None:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute("create table raw.orders (amount double, date date)")
        columns = warehouse.get_schema(TABLE)
        empty = profile_table(warehouse, TABLE, columns, as_of=AS_OF)
        warehouse.execute("insert into raw.orders values (null, null)")
        all_null = profile_table(warehouse, TABLE, columns, as_of=AS_OF)

    assert empty.row_count == 0
    assert all_null.row_count == 1
    assert empty.freshness_lag_seconds is None
    assert all_null.freshness_lag_seconds is None
    undefined_amount = {"min": None, "max": None, "mean": None, "p50": None, "p95": None}
    assert _metrics(empty, "amount") == {"distinct_count": 0, "null_pct": None} | undefined_amount
    assert _metrics(all_null, "amount") == {"distinct_count": 0, "null_pct": 100} | undefined_amount


def test_distribution_sample_is_bounded_to_the_selected_ingestion_window() -> None:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute(
            'create table raw.orders ("order amount" double, country varchar, '
            "_ingested_at timestamptz)"
        )
        warehouse.execute(
            "insert into raw.orders select 99, 'BR', $before from range(500)",
            {"before": AS_OF - timedelta(hours=2)},
        )
        warehouse.execute(
            "insert into raw.orders select 10, 'MX', $during from range(500)", {"during": AS_OF}
        )
        warehouse.execute("insert into raw.orders values ('inf', 'MX', $during)", {"during": AS_OF})
        columns = warehouse.get_schema(TABLE)
        window = (AS_OF - timedelta(minutes=1), AS_OF + timedelta(minutes=1))
        sample = sample_numeric_columns(warehouse, TABLE, columns, ingested_during=window)
        assert len(sample["order amount"]) in (127, 128)
        assert set(sample["order amount"]) == {10.0}
        assert sample_numeric_columns(warehouse, TABLE, columns[1:]) == {}
        assert sample_numeric_columns(
            warehouse,
            TABLE,
            columns,
            ingested_during=(AS_OF + timedelta(hours=1), AS_OF + timedelta(hours=2)),
        ) == {"order amount": []}
        snapshot = profile_table(warehouse, TABLE, columns, as_of=AS_OF, ingested_during=window)
        assert snapshot.row_count == 501
        assert [(item.segment, item.row_count) for item in snapshot.segment_volumes] == [
            ("country=MX", 501)
        ]


def test_non_finite_values_are_counted_and_do_not_affect_numeric_statistics() -> None:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute("create table raw.orders (amount double)")
        warehouse.execute("insert into raw.orders values ('nan'), ('inf'), ('-inf'), (20)")
        profile = profile_table(warehouse, TABLE, warehouse.get_schema(TABLE), as_of=AS_OF)

    assert profile.freshness_lag_seconds is None
    assert _metrics(profile, "amount") == {
        "null_pct": 0,
        "distinct_count": 4,
        "min": 20,
        "max": 20,
        "mean": 20,
        "p50": 20,
        "p95": 20,
    }


@pytest.mark.parametrize("data_type", ["date", "timestamp"])
def test_freshness_interprets_dates_and_naive_timestamps_as_utc(data_type: str) -> None:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("create schema raw")
        warehouse.execute(f"create table raw.orders (date {data_type})")
        warehouse.execute("insert into raw.orders values ('2026-01-05')")
        columns = warehouse.get_schema(TABLE)
        assert profile_table(warehouse, TABLE, columns, as_of=AS_OF).freshness_lag_seconds == 10800
        with pytest.raises(ValueError, match="timezone-aware"):
            profile_table(warehouse, TABLE, columns, as_of=AS_OF.replace(tzinfo=None))
