"""Tests for the 50-question ShopFlow SQL golden set and execution accuracy metrics (T-F4-12)."""

from decimal import Decimal
from pathlib import Path

import pytest
from evals.metrics.sql import (
    DEFAULT_SQL_ACCURACY_THRESHOLD,
    evaluate_sql_golden,
    load_golden_questions,
    results_match,
)

from datapulse_agents.guardrails.sql import validate_sql
from datapulse_core.interfaces import QueryResult
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.unit


def _seed_shopflow_warehouse(warehouse: DuckDBWarehouse) -> None:
    warehouse.execute("CREATE SCHEMA staging")
    warehouse.execute("CREATE SCHEMA marts")
    warehouse.execute(
        """
        CREATE TABLE staging.stg_customers (
            customer_id BIGINT,
            full_name VARCHAR,
            email VARCHAR,
            phone VARCHAR,
            country VARCHAR,
            city VARCHAR,
            created_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ
        )
        """
    )
    warehouse.execute(
        """
        INSERT INTO staging.stg_customers VALUES
            (1, 'Alice', 'a@example.com', '111', 'US', 'Austin',
             TIMESTAMPTZ '2026-01-01 01:00:00+00', TIMESTAMPTZ '2026-01-01 01:00:00+00'),
            (2, 'Bob', 'b@example.com', '222', 'MX', 'Monterrey',
             TIMESTAMPTZ '2026-01-01 02:00:00+00', TIMESTAMPTZ '2026-01-01 02:00:00+00'),
            (3, 'Carla', 'c@example.com', '333', 'BR', 'Sao Paulo',
             TIMESTAMPTZ '2026-01-02 03:00:00+00', TIMESTAMPTZ '2026-01-02 03:00:00+00'),
            (4, 'Dan', 'd@example.com', '444', 'US', 'Denver',
             TIMESTAMPTZ '2026-01-02 04:00:00+00', TIMESTAMPTZ '2026-01-02 04:00:00+00')
        """
    )
    warehouse.execute(
        """
        CREATE TABLE staging.stg_products (
            product_id BIGINT,
            sku VARCHAR,
            name VARCHAR,
            category VARCHAR,
            price DECIMAL(18, 2),
            is_active BOOLEAN,
            created_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ
        )
        """
    )
    warehouse.execute(
        """
        INSERT INTO staging.stg_products VALUES
            (10, 'SKU-10', 'Keyboard', 'electronics', 120.00, true,
             TIMESTAMPTZ '2026-01-01 00:00:00+00', TIMESTAMPTZ '2026-01-01 00:00:00+00'),
            (20, 'SKU-20', 'Mug', 'home', 25.00, true,
             TIMESTAMPTZ '2026-01-01 00:00:00+00', TIMESTAMPTZ '2026-01-01 00:00:00+00'),
            (30, 'SKU-30', 'Lamp', 'home', 60.00, false,
             TIMESTAMPTZ '2026-01-01 00:00:00+00', TIMESTAMPTZ '2026-01-01 00:00:00+00')
        """
    )
    warehouse.execute(
        """
        CREATE TABLE staging.stg_orders (
            order_id BIGINT,
            customer_id BIGINT,
            product_id BIGINT,
            quantity INTEGER,
            amount DECIMAL(18, 2),
            currency VARCHAR,
            country VARCHAR,
            channel VARCHAR,
            status VARCHAR,
            created_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ
        )
        """
    )
    warehouse.execute(
        """
        INSERT INTO staging.stg_orders VALUES
            (101, 1, 10, 1, 120.00, 'USD', 'US', 'web', 'placed',
             TIMESTAMPTZ '2026-01-01 05:00:00+00', TIMESTAMPTZ '2026-01-01 05:00:00+00'),
            (102, 2, 20, 2, 50.00, 'MXN', 'MX', 'mobile', 'placed',
             TIMESTAMPTZ '2026-01-01 06:00:00+00', TIMESTAMPTZ '2026-01-01 06:00:00+00'),
            (103, 1, 30, 1, 60.00, 'USD', 'US', 'web', 'cancelled',
             TIMESTAMPTZ '2026-01-02 07:00:00+00', TIMESTAMPTZ '2026-01-02 07:00:00+00'),
            (104, 3, 10, 2, 240.00, 'USD', 'BR', 'mobile', 'placed',
             TIMESTAMPTZ '2026-01-02 08:00:00+00', TIMESTAMPTZ '2026-01-02 08:00:00+00'),
            (105, 2, 20, 3, 75.00, 'MXN', 'MX', 'web', 'placed',
             TIMESTAMPTZ '2026-01-03 09:00:00+00', TIMESTAMPTZ '2026-01-03 09:00:00+00')
        """
    )
    warehouse.execute(
        """
        CREATE TABLE staging.stg_payments (
            payment_id VARCHAR,
            order_id BIGINT,
            amount DECIMAL(18, 2),
            currency VARCHAR,
            method VARCHAR,
            status VARCHAR,
            created_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ
        )
        """
    )
    warehouse.execute(
        """
        INSERT INTO staging.stg_payments VALUES
            ('p1', 101, 120.00, 'USD', 'card', 'captured',
             TIMESTAMPTZ '2026-01-01 05:05:00+00', TIMESTAMPTZ '2026-01-01 05:05:00+00'),
            ('p2', 102, 50.00, 'MXN', 'wallet', 'captured',
             TIMESTAMPTZ '2026-01-01 06:05:00+00', TIMESTAMPTZ '2026-01-01 06:05:00+00'),
            ('p3', 104, 240.00, 'USD', 'card', 'failed',
             TIMESTAMPTZ '2026-01-02 08:05:00+00', TIMESTAMPTZ '2026-01-02 08:05:00+00'),
            ('p4', 104, 240.00, 'USD', 'card', 'captured',
             TIMESTAMPTZ '2026-01-02 08:10:00+00', TIMESTAMPTZ '2026-01-02 08:10:00+00')
        """
    )
    warehouse.execute(
        """
        CREATE TABLE marts.daily_revenue AS
        WITH captured_orders AS (
            SELECT DISTINCT order_id FROM staging.stg_payments WHERE status = 'captured'
        )
        SELECT
            cast(o.created_at AS date) AS date,
            o.country,
            o.currency,
            count(*) AS order_count,
            sum(o.amount) AS revenue
        FROM staging.stg_orders AS o
        INNER JOIN captured_orders AS p ON o.order_id = p.order_id
        WHERE o.status = 'placed'
        GROUP BY 1, 2, 3
        """
    )
    warehouse.execute(
        """
        CREATE TABLE marts.customer_ltv AS
        SELECT
            c.customer_id,
            o.currency,
            count(*) AS order_count,
            sum(o.amount) AS lifetime_value
        FROM staging.stg_customers AS c
        INNER JOIN staging.stg_orders AS o ON c.customer_id = o.customer_id
        WHERE o.status = 'placed'
        GROUP BY 1, 2
        """
    )
    warehouse.execute(
        """
        CREATE TABLE marts.product_performance AS
        SELECT
            p.product_id,
            o.currency,
            count(*) AS order_count,
            sum(o.quantity) AS units_sold,
            sum(o.amount) AS revenue
        FROM staging.stg_products AS p
        INNER JOIN staging.stg_orders AS o ON p.product_id = o.product_id
        WHERE o.status = 'placed'
        GROUP BY 1, 2
        """
    )


def test_golden_set_has_50_valid_questions_covering_all_categories() -> None:
    questions = load_golden_questions()
    assert len(questions) == 50

    categories = {q.category for q in questions}
    assert categories == {"aggregation", "join", "date_filter", "window"}

    for item in questions:
        # Every reference query must pass the production read-only SQL guardrails.
        canonical = validate_sql(item.reference_sql)
        assert canonical


def test_all_50_golden_queries_execute_cleanly_and_meet_accuracy_threshold(tmp_path: Path) -> None:
    questions = load_golden_questions()
    with DuckDBWarehouse(tmp_path / "shopflow_eval.duckdb") as warehouse:
        _seed_shopflow_warehouse(warehouse)
        perfect = evaluate_sql_golden(
            questions,
            warehouse,
            lambda q: q.reference_sql,
            threshold=DEFAULT_SQL_ACCURACY_THRESHOLD,
        )
        assert perfect.total == 50
        assert perfect.matched == 50
        assert perfect.execution_accuracy == 1.0
        assert perfect.passed is True
        assert all(score == 1.0 for score in perfect.by_category.values())

        # Simulate 80% accuracy (40/50) -> still passes NFR-009 threshold.
        at_threshold = evaluate_sql_golden(
            questions,
            warehouse,
            lambda q: (
                q.reference_sql
                if int(q.id.split("_")[1]) <= 10 or q.category == "aggregation"
                else None
            ),
            threshold=0.80,
        )
        assert at_threshold.execution_accuracy >= 0.80
        assert at_threshold.passed is True

        # Simulate 0% accuracy -> fails threshold.
        failing = evaluate_sql_golden(questions, warehouse, lambda _q: None, threshold=0.80)
        assert failing.execution_accuracy == 0.0
        assert failing.passed is False


def test_results_match_handles_numeric_tolerance_and_row_ordering() -> None:
    ref = QueryResult(
        columns=("country", "rev"),
        rows=(("US", Decimal("120.00")), ("MX", Decimal("50.00"))),
        truncated=False,
    )
    reordered = QueryResult(
        columns=("c", "total"),
        rows=(("MX", 50.00001), ("US", 120.0)),
        truncated=False,
    )
    assert results_match(ref, reordered, ordered=False) is True
    assert results_match(ref, reordered, ordered=True) is False
