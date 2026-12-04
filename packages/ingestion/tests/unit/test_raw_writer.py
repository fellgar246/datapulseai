"""Tests for writing and retrying raw batches in DuckDB."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from datapulse_core.errors import WarehouseError
from datapulse_core.interfaces import RecordBatch, TableRef
from datapulse_core.schema import schema_hash
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_ingestion.writer import RawWriter

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 28, 15, tzinfo=UTC)
CREATED_AT = "2026-11-27T23:30:00-06:00"


@pytest.fixture
def warehouse() -> Iterator[DuckDBWarehouse]:
    with DuckDBWarehouse() as warehouse:
        yield warehouse


def _batch(batch_id: str, *rows: Mapping[str, Any], source: str = "shopflow") -> RecordBatch:
    records: Sequence[Mapping[str, Any]] = [
        {"created_at": CREATED_AT, "updated_at": NOW, **row} for row in rows
    ]
    return RecordBatch(source, batch_id, records, NOW - timedelta(minutes=1))


def test_each_raw_row_contains_control_columns(warehouse: DuckDBWarehouse) -> None:
    writer = RawWriter(warehouse, now=lambda: NOW)
    writer.write("orders", _batch("b1", {"id": 1}, {"id": 2}))

    digest = schema_hash(
        [
            ("id", "BIGINT"),
            ("created_at", "TIMESTAMP WITH TIME ZONE"),
            ("updated_at", "TIMESTAMP WITH TIME ZONE"),
        ]
    )
    assert warehouse.query(
        """
        select id, _ingested_at, _batch_id, _source, _schema_hash, _partition_date
        from raw.orders order by id
        """
    ).rows == (
        (1, NOW, "b1", "shopflow", digest, date(2026, 11, 28)),
        (2, NOW, "b1", "shopflow", digest, date(2026, 11, 28)),
    )


def test_writing_the_same_batch_replaces_its_rows(warehouse: DuckDBWarehouse) -> None:
    writer = RawWriter(warehouse)
    writer.write("orders", _batch("b1", {"id": 1}, {"id": 2}))
    writer.write("orders", _batch("b2", {"id": 3}))

    assert writer.write("orders", _batch("b1", {"id": 4}, {"id": 5})) == 2
    assert warehouse.query("select id, _batch_id from raw.orders order by id").rows == (
        (3, "b2"),
        (4, "b1"),
        (5, "b1"),
    )

    assert writer.write("orders", _batch("b1")) == 0
    assert warehouse.query("select id from raw.orders").rows == ((3,),)


def test_failed_retry_rolls_back_the_delete_and_schema_changes(warehouse: DuckDBWarehouse) -> None:
    writer = RawWriter(warehouse)
    writer.write("orders", _batch("b1", {"id": 1}))

    with pytest.raises(WarehouseError, match=r"(?i)could not convert"):
        writer.write("orders", _batch("b1", {"id": "bad", "added": 42}))

    assert warehouse.query("select id from raw.orders").rows == ((1,),)
    columns = warehouse.get_schema(TableRef("raw", "orders"))
    assert "added" not in {column.name for column in columns}


def test_new_columns_reach_raw_and_change_the_batch_hash(warehouse: DuckDBWarehouse) -> None:
    writer = RawWriter(warehouse)
    writer.write("orders", _batch("b1", {"id": 1, "amount": 4}))
    writer.write("orders", _batch("b2", {"amount_cents": 500, "id": 2}))

    first, second = warehouse.query(
        "select amount, amount_cents, _schema_hash from raw.orders order by id"
    ).rows
    assert first[:2] == (4, None)
    assert second[:2] == (None, 500)
    assert first[2] != second[2]


def test_watermark_uses_the_latest_instant_and_only_rows_of_the_source(
    warehouse: DuckDBWarehouse,
) -> None:
    writer = RawWriter(warehouse)
    assert writer.watermark("orders") is None

    writer.write(
        "orders",
        _batch("b1", {"updated_at": "2026-11-28T11:00:00-06:00"}, {"updated_at": NOW}),
    )
    writer.write("orders", _batch("b2", {"updated_at": "2026-11-28T21:00:00+03:00"}, source="alt"))

    assert writer.watermark("orders", "shopflow") == NOW + timedelta(hours=2)
    assert writer.watermark("orders", "alt") == NOW + timedelta(hours=3)
    assert writer.watermark("orders") == NOW + timedelta(hours=3)
    assert writer.watermark("orders", "unknown") is None
