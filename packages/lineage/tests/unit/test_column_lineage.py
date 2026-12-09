"""Trace compiled DuckDB queries with schemas supplied through Warehouse."""

from collections.abc import Iterator

import pytest
from structlog.testing import capture_logs

from datapulse_core.interfaces import TableRef
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_lineage.graph import Edge
from datapulse_lineage.ingest.column_lineage import CompiledModel, extract_column_lineage

pytestmark = pytest.mark.unit
REVENUE = TableRef("marts", "daily_revenue")


@pytest.fixture
def warehouse() -> Iterator[DuckDBWarehouse]:
    with DuckDBWarehouse(":memory:") as warehouse:
        warehouse.execute("create schema staging")
        warehouse.execute("create schema marts")
        warehouse.execute(
            "create table staging.stg_orders(order_id int, amount_usd decimal(12, 2))"
        )
        warehouse.execute(
            "create table staging.stg_payments(order_id int, refund_usd decimal(12, 2))"
        )
        yield warehouse


def test_revenue_depends_on_usd_amount_through_cte_and_star(warehouse: DuckDBWarehouse) -> None:
    warehouse.execute(
        "create table marts.daily_revenue(revenue_usd decimal(12, 2), order_count int)"
    )
    sql = """
        with amounts as (
            select o.* from "memory"."staging"."stg_orders" as o
        )
        select sum(coalesce(a.amount_usd - p.refund_usd, a.amount_usd)) as revenue_usd,
               count(*) as order_count
        from amounts a
        left join staging.stg_payments p on a.order_id = p.order_id
    """
    with capture_logs() as logs:
        graph = extract_column_lineage(
            warehouse, [CompiledModel(REVENUE, sql, '"memory"."marts"."daily_revenue"')]
        )
    assert logs == []
    assert graph.outputs == ("marts.daily_revenue.revenue_usd", "marts.daily_revenue.order_count")
    assert set(graph.edges) == {
        Edge("staging.stg_orders.amount_usd", "marts.daily_revenue.revenue_usd", "sqlglot"),
        Edge("staging.stg_payments.refund_usd", "marts.daily_revenue.revenue_usd", "sqlglot"),
    }


def test_unresolved_projection_warns_but_keeps_resolved_neighbors(
    warehouse: DuckDBWarehouse,
) -> None:
    warehouse.execute(
        "create table marts.daily_revenue(valid decimal(12, 2), invalid int, ambiguous int)"
    )
    sql = """
        with amounts as (
            select * from staging.stg_orders
        )
        select a.amount_usd as valid, a.removed_column as invalid, order_id as ambiguous
        from amounts a join staging.stg_payments p on a.order_id = p.order_id
    """
    with capture_logs() as logs:
        graph = extract_column_lineage(warehouse, [CompiledModel(REVENUE, sql)])
    assert graph.edges == (
        Edge("staging.stg_orders.amount_usd", "marts.daily_revenue.valid", "sqlglot"),
    )
    assert {entry["column"] for entry in logs} == {"invalid", "ambiguous"}
    assert all(
        item["event"] == "column_lineage_unresolved" and item["log_level"] == "warning"
        for item in logs
    )


def test_union_traces_each_branch_and_resolves_unique_unqualified_relations(
    warehouse: DuckDBWarehouse,
) -> None:
    warehouse.execute("create table marts.daily_revenue(revenue_usd decimal(12, 2))")
    sql = """
        select amount_usd as revenue_usd from stg_orders
        union all
        select refund_usd from stg_payments
    """
    graph = extract_column_lineage(warehouse, [CompiledModel(REVENUE, sql)])
    assert set(graph.edges) == {
        Edge("staging.stg_orders.amount_usd", "marts.daily_revenue.revenue_usd", "sqlglot"),
        Edge("staging.stg_payments.refund_usd", "marts.daily_revenue.revenue_usd", "sqlglot"),
    }


def test_unknown_catalog_does_not_match_same_named_warehouse_table(
    warehouse: DuckDBWarehouse,
) -> None:
    warehouse.execute("create table marts.daily_revenue(revenue_usd decimal(12, 2))")
    sql = 'select amount_usd as revenue_usd from "external"."staging"."stg_orders"'
    with capture_logs() as logs:
        graph = extract_column_lineage(
            warehouse, [CompiledModel(REVENUE, sql, '"memory"."marts"."daily_revenue"')]
        )
    assert not graph.edges
    assert logs[0]["column"] == "revenue_usd"


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        (None, "missing_compiled_sql"),
        ("select (", "ParseError"),
        ("select 1; select 2", "expected_one_query"),
    ],
)
def test_warns_on_unusable_compiled_sql(
    warehouse: DuckDBWarehouse, sql: str | None, reason: str
) -> None:
    warehouse.execute("create table marts.daily_revenue(revenue_usd int)")
    with capture_logs() as logs:
        graph = extract_column_lineage(warehouse, [CompiledModel(REVENUE, sql)])
    assert not graph.outputs
    assert logs[0]["reason"] == reason
