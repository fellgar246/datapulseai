"""Tests for the DuckDB warehouse adapter."""

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from datapulse_core.errors import (
    InvalidInputError,
    NotFoundError,
    QueryTimeoutError,
    WarehouseError,
)
from datapulse_core.interfaces import ColumnSchema, PartitionSpec, TableRef, Warehouse
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.unit

ORDERS = TableRef("staging", "stg_orders")


@pytest.fixture
def warehouse() -> Iterator[DuckDBWarehouse]:
    with DuckDBWarehouse() as wh:
        wh.execute("create schema staging")
        wh.execute(
            """
            create table staging.stg_orders as
            select
                i as order_id,
                case when i % 2 = 0 then 'MX' else 'US' end as country,
                date '2026-11-26' + cast(i % 3 as integer) as order_date,
                i * 10.5 as amount_usd
            from range(1, 31) t(i)
            """
        )
        yield wh


def test_dialect_and_protocol(warehouse: DuckDBWarehouse) -> None:
    as_protocol: Warehouse = warehouse
    assert as_protocol.dialect == "duckdb"


def test_query_returns_columns_and_rows(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.query(
        "select country, count(*) as n from staging.stg_orders group by 1 order by 1"
    )

    assert result.columns == ("country", "n")
    assert result.rows == (("MX", 15), ("US", 15))
    assert not result.truncated
    assert result.elapsed_ms >= 0


def test_query_binds_named_parameters(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.query(
        "select count(*) from staging.stg_orders where country = $country", {"country": "MX"}
    )

    assert result.rows == ((15,),)


def test_query_enforces_limit_and_reports_truncation(warehouse: DuckDBWarehouse) -> None:
    result = warehouse.query("select order_id from staging.stg_orders order by 1;", limit=5)

    assert [row[0] for row in result.rows] == [1, 2, 3, 4, 5]
    assert result.truncated

    exact = warehouse.query("select order_id from staging.stg_orders", limit=30)
    assert exact.row_count == 30
    assert not exact.truncated


def test_query_rejects_non_positive_limits(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(InvalidInputError, match="limit"):
        warehouse.query("select 1", limit=0)


def test_query_times_out(warehouse: DuckDBWarehouse) -> None:
    slow = "select sum(a.range * b.range) from range(100000000) a, range(100000000) b"

    with pytest.raises(QueryTimeoutError) as exc_info:
        warehouse.query(slow, timeout_s=0.2)

    assert exc_info.value.context["timeout_s"] == 0.2
    # The connection stays usable after an interrupted query.
    assert warehouse.query("select 1").rows == ((1,),)


def test_query_errors_are_wrapped(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(WarehouseError, match="does_not_exist"):
        warehouse.query("select * from staging.does_not_exist")


def test_list_tables_filters_by_schema_and_skips_system_tables(
    warehouse: DuckDBWarehouse,
) -> None:
    warehouse.execute("create schema marts")
    warehouse.execute("create table marts.daily_revenue (day date, revenue double)")

    assert warehouse.list_tables() == [TableRef("marts", "daily_revenue"), ORDERS]
    assert warehouse.list_tables("staging") == [ORDERS]
    assert warehouse.list_tables("missing") == []


def test_get_schema_returns_ordered_columns(warehouse: DuckDBWarehouse) -> None:
    columns = warehouse.get_schema(ORDERS)

    assert [column.name for column in columns] == [
        "order_id",
        "country",
        "order_date",
        "amount_usd",
    ]
    assert columns[1] == ColumnSchema(name="country", data_type="VARCHAR", nullable=True, ordinal=2)


def test_get_schema_of_missing_table_raises_not_found(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(NotFoundError, match=r"staging\.nope"):
        warehouse.get_schema(TableRef("staging", "nope"))


def test_clone_partition_copies_only_matching_rows(warehouse: DuckDBWarehouse) -> None:
    clone = warehouse.clone_partition(
        ORDERS,
        PartitionSpec({"country": "MX", "order_date": date(2026, 11, 27)}),
        target_schema="sandbox",
    )

    assert clone == TableRef("sandbox", "stg_orders")
    assert warehouse.get_schema(clone) == warehouse.get_schema(ORDERS)
    rows = warehouse.query(f"select distinct country, order_date from {clone}").rows
    assert rows == (("MX", date(2026, 11, 27)),)
    # Writes to the clone never reach the source table.
    warehouse.execute(f"delete from {clone}")
    assert warehouse.query(f"select count(*) from {ORDERS}").rows == ((30,),)


def test_clone_partition_replaces_previous_clone(warehouse: DuckDBWarehouse) -> None:
    warehouse.clone_partition(ORDERS, PartitionSpec({"country": "MX"}), "sandbox")
    clone = warehouse.clone_partition(ORDERS, PartitionSpec(), "sandbox")

    assert warehouse.query(f"select count(*) from {clone}").rows == ((30,),)


@pytest.mark.parametrize("target", ["raw", "staging", "marts", "sim"])
def test_clone_partition_refuses_protected_schemas(warehouse: DuckDBWarehouse, target: str) -> None:
    with pytest.raises(InvalidInputError, match="protected"):
        warehouse.clone_partition(ORDERS, PartitionSpec(), target)


def test_clone_partition_rejects_unsafe_target_schema(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(InvalidInputError, match="identifier"):
        warehouse.clone_partition(ORDERS, PartitionSpec(), "sandbox; drop schema staging")


def test_read_only_warehouse_rejects_writes(tmp_path: Path) -> None:
    path = tmp_path / "warehouse.duckdb"
    with DuckDBWarehouse(path) as writable:
        writable.execute("create table t as select 1 as x")

    with DuckDBWarehouse(path, read_only=True) as read_only:
        assert read_only.query("select x from t").rows == ((1,),)
        with pytest.raises(WarehouseError, match="read-only"):
            read_only.execute("insert into t values (2)")


def test_agent_warehouse_locks_read_only_and_external_access_settings(tmp_path: Path) -> None:
    path = tmp_path / "warehouse.duckdb"
    with DuckDBWarehouse(path) as writable:
        writable.execute("create table fixture as select 1 as x")

    with DuckDBWarehouse.for_agent(path) as reader:
        settings = reader.query(
            """select current_setting('access_mode'), current_setting('enable_external_access'),
                      current_setting('autoload_known_extensions'),
                      current_setting('lock_configuration')"""
        )
        assert settings.rows == (("read_only", False, False, True),)
        with pytest.raises(WarehouseError, match="read-only"):
            reader.execute("update fixture set x = 2")
        assert reader.query("select x from fixture").rows == ((1,),)


def test_operations_after_close_fail(tmp_path: Path) -> None:
    wh = DuckDBWarehouse(tmp_path / "w.duckdb")
    wh.close()
    wh.close()  # closing twice is harmless

    with pytest.raises(WarehouseError, match="closed"):
        wh.query("select 1")


def test_query_rejects_non_positive_timeouts(warehouse: DuckDBWarehouse) -> None:
    with pytest.raises(InvalidInputError, match="timeout_s"):
        warehouse.query("select 1", timeout_s=0)
