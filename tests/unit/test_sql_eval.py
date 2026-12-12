"""Tests for the ShopFlow SQL golden set and execution accuracy metrics."""

from decimal import Decimal
from pathlib import Path

import pytest
from evals.metrics.sql import (
    DEFAULT_SQL_ACCURACY_THRESHOLD,
    SqlCandidate,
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
            cast(o.created_at AT TIME ZONE 'UTC' AS date) AS date,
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


def test_all_50_reference_queries_execute_and_the_scorer_reports_thresholds(tmp_path: Path) -> None:
    questions = load_golden_questions()
    with DuckDBWarehouse(tmp_path / "shopflow_eval.duckdb") as warehouse:
        _seed_shopflow_warehouse(warehouse)
        references = {question.question: question.reference_sql for question in questions}

        def run_reference(sql: str) -> QueryResult:
            return warehouse.query(sql, limit=200)

        def fixture_answer(question: str) -> SqlCandidate:
            sql = references[question]
            return SqlCandidate(sql=sql, result=run_reference(sql))

        perfect = evaluate_sql_golden(
            questions,
            run_reference,
            fixture_answer,
            threshold=DEFAULT_SQL_ACCURACY_THRESHOLD,
        )
        assert perfect.total == 50
        assert perfect.matched == 50
        assert perfect.execution_accuracy == 1.0
        assert perfect.passed is True
        assert all(score == 1.0 for score in perfect.by_category.values())

        correct = {question.question for question in questions[:40]}
        at_threshold = evaluate_sql_golden(
            questions,
            run_reference,
            lambda question: fixture_answer(question) if question in correct else SqlCandidate(),
            threshold=0.80,
        )
        assert at_threshold.execution_accuracy == 0.80
        assert at_threshold.passed is True

        # Simulate 0% accuracy -> fails threshold.
        failing = evaluate_sql_golden(
            questions,
            run_reference,
            lambda _question: SqlCandidate(error="guardrail rejection"),
            threshold=0.80,
        )
        assert failing.execution_accuracy == 0.0
        assert failing.passed is False
        assert failing.results[0].error == "guardrail rejection"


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


def test_truncated_unordered_reference_fails_before_scoring() -> None:
    valid, unordered, *_ = load_golden_questions()
    complete = QueryResult(columns=("n",), rows=((1,),), truncated=False)
    truncated = QueryResult(columns=("n",), rows=((1,),), truncated=True)
    references = {valid.reference_sql: complete, unordered.reference_sql: truncated}
    submitted: list[str] = []

    def answer(question: str) -> SqlCandidate:
        submitted.append(question)
        return SqlCandidate()

    with pytest.raises(ValueError, match=f"{unordered.id} requires explicit ordering"):
        evaluate_sql_golden([valid, unordered], references.__getitem__, answer)
    assert submitted == []


def test_sql_date_filters_use_utc_midnight_and_preserve_placed_status(tmp_path: Path) -> None:
    by_id = {q.id: q for q in load_golden_questions()}
    with DuckDBWarehouse(tmp_path / "utc_midnight.duckdb") as warehouse:
        warehouse.execute("CREATE SCHEMA staging")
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
                (1, 1, 10, 1, 100.00, 'USD', 'US', 'web', 'placed',
                 TIMESTAMPTZ '2026-01-01 23:30:00+00', TIMESTAMPTZ '2026-01-01 23:30:00+00'),
                (2, 1, 10, 1, 50.00, 'USD', 'US', 'web', 'cancelled',
                 TIMESTAMPTZ '2026-01-01 23:45:00+00', TIMESTAMPTZ '2026-01-01 23:45:00+00'),
                (3, 2, 20, 1, 200.00, 'USD', 'US', 'web', 'placed',
                 TIMESTAMPTZ '2026-01-02 00:30:00+00', TIMESTAMPTZ '2026-01-02 00:30:00+00'),
                (4, 2, 20, 1, 80.00, 'USD', 'US', 'web', 'placed',
                 TIMESTAMPTZ '2026-01-02 23:30:00+00', TIMESTAMPTZ '2026-01-02 23:30:00+00'),
                (5, 3, 20, 1, 999.00, 'USD', 'US', 'web', 'cancelled',
                 TIMESTAMPTZ '2026-01-02 12:00:00+00', TIMESTAMPTZ '2026-01-02 12:00:00+00'),
                (6, 3, 20, 1, 300.00, 'USD', 'US', 'web', 'placed',
                 TIMESTAMPTZ '2026-01-03 00:15:00+00', TIMESTAMPTZ '2026-01-03 00:15:00+00')
            """
        )

        # date_02: all orders on 2026-01-01 UTC (rows 1 and 2, NOT row 3 at 00:30 next day)
        res_02 = warehouse.query(by_id["date_02"].reference_sql, limit=200)
        assert res_02.rows == ((2,),)

        # date_04: placed orders on 2026-01-01 through 2026-01-02 UTC inclusive
        # (rows 1, 3, 4; excludes cancelled rows 2 & 5 and 2026-01-03 row 6)
        res_04 = warehouse.query(by_id["date_04"].reference_sql, limit=200)
        assert res_04.rows == ((3,),)

        # date_10: average amount of placed orders on 2026-01-02 UTC
        # (rows 3 & 4 -> (200 + 80) / 2 = 140.0; excludes cancelled row 5 and adjacent UTC days)
        res_10 = warehouse.query(by_id["date_10"].reference_sql, limit=200)
        assert res_10.rows == ((pytest.approx(140.0),),)


def test_sql_window_and_having_respect_multi_row_day_grain_and_ties(tmp_path: Path) -> None:
    by_id = {q.id: q for q in load_golden_questions()}
    with DuckDBWarehouse(tmp_path / "grain_ties.duckdb") as warehouse:
        warehouse.execute("CREATE SCHEMA marts")
        warehouse.execute(
            """
            CREATE TABLE marts.daily_revenue (
                date DATE,
                country VARCHAR,
                currency VARCHAR,
                order_count BIGINT,
                revenue DECIMAL(18, 2)
            )
            """
        )
        # Multiple rows per calendar day: on 2026-01-01 each row has revenue <= 60 (below 100),
        # while the daily total is 120.00 (> 100 -> caught by HAVING, missed by WHERE).
        # On 2026-01-02 the daily total is 400.00. On 2026-01-03 the daily total is 80.00 (<= 100).
        warehouse.execute(
            """
            INSERT INTO marts.daily_revenue VALUES
                (DATE '2026-01-01', 'US', 'USD', 2, 60.00),
                (DATE '2026-01-01', 'MX', 'MXN', 1, 60.00),
                (DATE '2026-01-02', 'US', 'USD', 3, 250.00),
                (DATE '2026-01-02', 'BR', 'BRL', 2, 150.00),
                (DATE '2026-01-03', 'US', 'USD', 1, 80.00)
            """
        )
        warehouse.execute(
            """
            CREATE TABLE marts.customer_ltv (
                customer_id BIGINT,
                currency VARCHAR,
                order_count BIGINT,
                lifetime_value DECIMAL(18, 2)
            )
            """
        )
        warehouse.execute(
            """
            INSERT INTO marts.customer_ltv VALUES
                (10, 'USD', 2, 300.00),
                (20, 'USD', 3, 300.00),
                (30, 'USD', 1, 200.00)
            """
        )

        # date_03: total daily revenue aggregated across countries/currencies
        res_date_03 = warehouse.query(by_id["date_03"].reference_sql, limit=200)
        assert [(str(r[0]), r[1]) for r in res_date_03.rows] == [
            ("2026-01-01", Decimal("120.00")),
            ("2026-01-02", Decimal("400.00")),
            ("2026-01-03", Decimal("80.00")),
        ]

        # date_11: HAVING sum(revenue) > 100 includes 2026-01-01 (60+60=120) and excludes 2026-01-03
        res_date_11 = warehouse.query(by_id["date_11"].reference_sql, limit=200)
        assert [(str(r[0]), r[1]) for r in res_date_11.rows] == [
            ("2026-01-01", Decimal("120.00")),
            ("2026-01-02", Decimal("400.00")),
        ]

        # win_01: running total across aggregated daily totals (120, 520, 600)
        res_win_01 = warehouse.query(by_id["win_01"].reference_sql, limit=200)
        assert [(str(r[0]), r[1], r[2]) for r in res_win_01.rows] == [
            ("2026-01-01", Decimal("120.00"), Decimal("120.00")),
            ("2026-01-02", Decimal("400.00"), Decimal("520.00")),
            ("2026-01-03", Decimal("80.00"), Decimal("600.00")),
        ]

        # win_04: day-over-day revenue change on aggregated daily totals (NULL, +280, -320)
        res_win_04 = warehouse.query(by_id["win_04"].reference_sql, limit=200)
        assert [(str(r[0]), r[1]) for r in res_win_04.rows] == [
            ("2026-01-01", None),
            ("2026-01-02", Decimal("280.00")),
            ("2026-01-03", Decimal("-320.00")),
        ]

        # win_08: 2-day rolling average on aggregated daily totals (120, 260, 240)
        res_win_08 = warehouse.query(by_id["win_08"].reference_sql, limit=200)
        assert [r[1] for r in res_win_08.rows] == [
            pytest.approx(120.0),
            pytest.approx(260.0),
            pytest.approx(240.0),
        ]

        # win_05: DENSE_RANK with ties -> ranks 1, 1, 2 (not RANK 1, 1, 3)
        res_win_05 = warehouse.query(by_id["win_05"].reference_sql, limit=200)
        assert res_win_05.rows == (
            (10, "USD", Decimal("300.00"), 1),
            (20, "USD", Decimal("300.00"), 1),
            (30, "USD", Decimal("200.00"), 2),
        )


def test_sql_bounded_window_queries_are_deterministic_over_200_rows(tmp_path: Path) -> None:
    by_id = {q.id: q for q in load_golden_questions()}
    with DuckDBWarehouse(tmp_path / "over_200.duckdb") as warehouse:
        warehouse.execute("CREATE SCHEMA staging")
        warehouse.execute("CREATE SCHEMA marts")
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
            CREATE TABLE marts.customer_ltv (
                customer_id BIGINT,
                currency VARCHAR,
                order_count BIGINT,
                lifetime_value DECIMAL(18, 2)
            )
            """
        )
        warehouse.execute(
            """
            INSERT INTO staging.stg_orders
            SELECT
                i AS order_id,
                (i % 40) + 1 AS customer_id,
                (i % 10) + 1 AS product_id,
                1 AS quantity,
                CAST((i % 25) * 10 + 5 AS DECIMAL(18, 2)) AS amount,
                'USD' AS currency,
                'US' AS country,
                'web' AS channel,
                'placed' AS status,
                TIMESTAMPTZ '2026-01-01 00:00:00+00' + (i % 50) * INTERVAL '1 hour' AS created_at,
                TIMESTAMPTZ '2026-01-01 00:00:00+00' + (i % 50) * INTERVAL '1 hour' AS updated_at
            FROM range(1, 251) AS t(i)
            """
        )
        warehouse.execute(
            """
            INSERT INTO marts.customer_ltv
            SELECT
                i AS customer_id,
                CASE WHEN i % 2 = 0 THEN 'USD' ELSE 'MXN' END AS currency,
                2 AS order_count,
                CAST((i % 30) * 100 AS DECIMAL(18, 2)) AS lifetime_value
            FROM range(1, 251) AS t(i)
            """
        )

        for qid in ("win_05", "win_09", "win_11"):
            first = warehouse.query(by_id[qid].reference_sql, limit=200)
            second = warehouse.query(by_id[qid].reference_sql, limit=200)
            assert len(first.rows) == 50, f"{qid} should return 50 bounded rows"
            assert first.truncated is False, f"{qid} must not hit the 200-row cap"
            assert first.rows == second.rows, f"{qid} ordering must be deterministic"
