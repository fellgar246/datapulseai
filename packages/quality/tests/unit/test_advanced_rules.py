from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from datapulse_core.errors import InvalidInputError, WarehouseError
from datapulse_core.interfaces import TableRef
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_quality.compiler import RuleObservation, compile_rule
from datapulse_quality.loader import load_rule_file
from datapulse_quality.schema import (
    CustomSqlRule,
    FreshnessRule,
    ReconciliationRule,
    ReferentialRule,
)

pytestmark = pytest.mark.unit

DATASET = TableRef("staging", "orders")
AS_OF = datetime(2026, 12, 5, 3, tzinfo=timezone(-timedelta(hours=6)))


@pytest.fixture
def warehouse() -> Iterator[DuckDBWarehouse]:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("CREATE SCHEMA staging")
        warehouse.execute(
            "CREATE TABLE staging.orders (id INT, customer_id INT, created_at TIMESTAMP)"
        )
        warehouse.execute("CREATE TABLE staging.customers (id INT)")
        warehouse.execute("INSERT INTO staging.customers VALUES (10), (10), (NULL)")
        warehouse.execute(
            """INSERT INTO staging.orders VALUES
                (1, 10, TIMESTAMP '2026-12-05 05:00:00'),
                (2, 20, TIMESTAMP '2026-12-05 06:00:00'),
                (3, NULL, NULL)"""
        )
        yield warehouse


def test_freshness_uses_latest_timestamp_and_the_supplied_clock(warehouse: DuckDBWarehouse) -> None:
    rule = FreshnessRule(id="recent", type="freshness", column="created_at", max_lag="3h")
    same_hour = compile_rule(DATASET, rule, as_of=AS_OF)
    stricter = compile_rule(DATASET, rule.model_copy(update={"max_lag": "120m"}), as_of=AS_OF)

    assert same_hour.threshold == {"max_lag_seconds": 10800}
    assert same_hour.evaluate(warehouse) == RuleObservation(10800, True, [])
    failed = stricter.evaluate(warehouse)
    assert failed.passed is False
    assert failed.observed_value == 10800
    assert sorted(row["id"] for row in failed.failing_rows) == [1, 2, 3]


def test_freshness_without_observations_and_with_database_clock(warehouse: DuckDBWarehouse) -> None:
    rule = FreshnessRule(id="recent", type="freshness", column="created_at", max_lag="1d")
    compiled = compile_rule(DATASET, rule)

    warehouse.execute(
        "UPDATE staging.orders SET created_at = CURRENT_TIMESTAMP + INTERVAL '2 days'"
    )
    assert compiled.evaluate(warehouse).passed

    warehouse.execute("UPDATE staging.orders SET created_at = NULL WHERE id = 3")
    warehouse.execute("DELETE FROM staging.orders WHERE id <> 3")
    assert compiled.evaluate(warehouse) == RuleObservation(
        None, False, [{"id": 3, "customer_id": None, "created_at": None}]
    )
    warehouse.execute("DELETE FROM staging.orders")
    assert compiled.evaluate(warehouse) == RuleObservation(None, False, [])
    with pytest.raises(InvalidInputError, match="timezone-aware"):
        compile_rule(DATASET, rule, as_of=datetime(2026, 12, 5))


def test_referential_count_excludes_null_keys_and_matches_against_duplicate_targets(
    warehouse: DuckDBWarehouse,
) -> None:
    rule = ReferentialRule(
        id="customers", type="referential", column="customer_id", ref="staging.customers.id"
    )
    compiled = compile_rule(DATASET, rule)

    assert compiled.evaluate(warehouse) == RuleObservation(
        1,
        False,
        [
            {
                "id": 2,
                "customer_id": 20,
                "created_at": datetime(2026, 12, 5, 6),
            }
        ],
    )
    warehouse.execute("INSERT INTO staging.customers VALUES (20)")
    assert compiled.evaluate(warehouse) == RuleObservation(0, True, [])


@pytest.mark.parametrize(
    ("left", "right", "tolerance", "expected", "passed"),
    [
        (100, 100.5, 0.5, 0.5, True),
        (100, 99, 0.5, 1, False),
        (-50, -51, 2, 2, True),
        (0, 0, 0, 0, True),
        (0, 5, 100, None, False),
        (None, 5, 100, None, False),
        (100, None, 100, None, False),
        (float("inf"), 5, 100, None, False),
        (1e-300, 1e300, 100, None, False),
    ],
)
def test_reconciliation_observes_absolute_percentage_against_the_left_query(
    warehouse: DuckDBWarehouse,
    left: float | None,
    right: float | None,
    tolerance: float,
    expected: float | None,
    passed: bool,
) -> None:
    rule = ReconciliationRule(
        id="match",
        type="reconciliation",
        left="SELECT :left",
        right="SELECT $right",
        tolerance_pct=tolerance,
    )
    compiled = compile_rule(DATASET, rule, parameters={"left": left, "right": right})
    expected_sample = [] if passed else [{"left_value": left, "right_value": right}]

    assert compiled.threshold == {"tolerance_pct": tolerance}
    assert compiled.evaluate(warehouse) == RuleObservation(expected, passed, expected_sample)


def test_reconciliation_loads_shopflow_rule_and_detects_count_mismatch(
    warehouse: DuckDBWarehouse,
) -> None:
    root = Path(__file__).resolve().parents[4]
    document = load_rule_file(root / "rules" / "marts.daily_revenue.yaml")
    compiled = compile_rule(TableRef.parse(document.dataset), document.rules[0])
    warehouse.execute("CREATE SCHEMA marts")
    warehouse.execute("CREATE TABLE staging.stg_orders (order_id INT, status VARCHAR)")
    warehouse.execute("CREATE TABLE staging.stg_payments (order_id INT, status VARCHAR)")
    warehouse.execute("CREATE TABLE marts.daily_revenue (order_count INT)")
    warehouse.execute("INSERT INTO staging.stg_orders VALUES (1, 'placed')")
    warehouse.execute("INSERT INTO staging.stg_payments VALUES (1, 'captured'), (1, 'captured')")
    warehouse.execute("INSERT INTO marts.daily_revenue VALUES (1)")

    assert compiled.evaluate(warehouse) == RuleObservation(0, True, [])
    warehouse.execute("INSERT INTO marts.daily_revenue VALUES (1)")
    assert compiled.evaluate(warehouse) == RuleObservation(
        100, False, [{"left_value": 1, "right_value": 2}]
    )


def test_reconciliation_requires_one_number_per_query(warehouse: DuckDBWarehouse) -> None:
    rule = ReconciliationRule(
        id="scalar",
        type="reconciliation",
        left="SELECT id FROM staging.orders",
        right="SELECT 1",
        tolerance_pct=0,
    )
    with pytest.raises(WarehouseError, match="More than one row"):
        compile_rule(DATASET, rule).evaluate(warehouse)


def test_custom_select_counts_failing_rows_and_binds_named_input(
    warehouse: DuckDBWarehouse,
) -> None:
    rule = CustomSqlRule(
        id="custom",
        type="custom_sql",
        sql="""WITH failures AS (
                 SELECT id FROM staging.orders WHERE CAST(created_at AS DATE) = :date
               ) SELECT id FROM failures UNION ALL SELECT id FROM failures""",
    )
    compiled = compile_rule(DATASET, rule, parameters={"date": date(2026, 12, 5)})
    observation = compiled.evaluate(warehouse)

    assert observation.observed_value == 4
    assert observation.passed is False
    assert sorted(row["id"] for row in observation.failing_rows) == [1, 1, 2, 2]
    assert compiled.params == {"rule_input_date": date(2026, 12, 5)}
    assert compile_rule(DATASET, rule, parameters={"date": date(2026, 12, 6)}).evaluate(
        warehouse
    ) == (RuleObservation(0, True, []))


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT (", "valid SELECT"),
        ("SELECT 1; SELECT 2", "single SELECT"),
        ("VALUES (1) UNION ALL VALUES (2)", "single SELECT"),
        ("CREATE TABLE temporary_example (id INT)", "single SELECT"),
        ("SELECT 1 INTO temporary_example", "read-only SELECT"),
        ("SELECT unregistered_function()", "recognized functions"),
        ("SELECT * FROM 'example.csv'", "named warehouse tables"),
        ("SELECT * FROM UNRECOGNIZED_TABLE_FUNCTION()", "named warehouse tables"),
        ("SELECT ?", "named parameters"),
        ("SELECT :date", "missing rule SQL parameter 'date'"),
    ],
)
def test_custom_select_rejects_invalid_or_unsupported_sql(sql: str, reason: str) -> None:
    rule = CustomSqlRule(id="custom", type="custom_sql", sql=sql)

    with pytest.raises(InvalidInputError, match=reason):
        compile_rule(DATASET, rule)


def test_reconciliation_applies_read_only_validation_to_both_queries() -> None:
    rule = ReconciliationRule(
        id="match",
        type="reconciliation",
        left="SELECT 1",
        right="SELECT 1; SELECT 2",
        tolerance_pct=0,
    )
    with pytest.raises(InvalidInputError, match="single SELECT"):
        compile_rule(DATASET, rule)


def test_custom_select_limits_sample_and_accepts_a_trailing_comment(
    warehouse: DuckDBWarehouse,
) -> None:
    rule = CustomSqlRule(id="sample", type="custom_sql", sql="SELECT * FROM range(25); -- sample")

    observed = compile_rule(DATASET, rule).evaluate(warehouse)

    assert observed.observed_value == 25
    assert len(observed.failing_rows) == 20
