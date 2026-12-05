from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_core.interfaces import TableRef, Warehouse
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_quality.compiler import RuleObservation, compile_rule
from datapulse_quality.schema import (
    AcceptedValuesRule,
    FreshnessRule,
    NotNullRule,
    RangeRule,
    RegexRule,
    RowCountRule,
    Rule,
    UniqueRule,
)

pytestmark = pytest.mark.unit

DATASET = TableRef("staging", "orders")
CASES: list[tuple[Rule, list[int]]] = [
    (NotNullRule(id="required", type="not_null", column="order_id"), [4, 5]),
    (UniqueRule(id="distinct", type="unique", column="order_id"), [1, 2]),
    (
        AcceptedValuesRule(
            id="channels", type="accepted_values", column="channel", values=["web", "seller's app"]
        ),
        [2],
    ),
    (RangeRule(id="amounts", type="range", column="amount", min=0, max=100), [3, 5]),
    (RegexRule(id="currency", type="regex", column="currency", pattern="^[A-Z]{3}$"), [2]),
    (RowCountRule(id="volume", type="row_count", min=1, max=5), [1, 2, 3, 4, 5, 6]),
]


@pytest.fixture
def warehouse() -> Iterator[DuckDBWarehouse]:
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("CREATE SCHEMA staging")
        warehouse.execute(
            """CREATE TABLE staging.orders (
                id INTEGER, order_id INTEGER, channel VARCHAR, amount DOUBLE, currency VARCHAR
            )"""
        )
        warehouse.execute(
            """INSERT INTO staging.orders VALUES
                (1, 10, 'web', 0, 'USD'),
                (2, 10, 'store', 100, 'usd'),
                (3, 20, 'seller''s app', 101, 'MXN'),
                (4, NULL, NULL, NULL, NULL),
                (5, NULL, 'web', -1, 'USD'),
                (6, 30, 'web', 50, 'EUR')"""
        )
        yield warehouse


def test_duckdb_sql_matches_basic_rule_snapshot() -> None:
    snapshot = Path(__file__).parent / "snapshots" / "basic_rules.sql"
    sql = "\n\n".join(f"-- {rule.type}\n{compile_rule(DATASET, rule).sql};" for rule, _ in CASES)

    assert sql + "\n" == snapshot.read_text(encoding="utf-8")


@pytest.mark.parametrize(("rule", "failing_ids"), CASES, ids=[rule.type for rule, _ in CASES])
def test_basic_rules_return_observation_and_failing_rows(
    warehouse: DuckDBWarehouse, rule: Rule, failing_ids: list[int]
) -> None:
    compiled = compile_rule(DATASET, rule, dialect=warehouse.dialect)
    monitored = Mock(spec=Warehouse, wraps=warehouse)

    observation = compiled.evaluate(monitored)

    monitored.query.assert_called_once_with(compiled.sql, compiled.params)
    assert observation.passed is False
    assert observation.observed_value == len(failing_ids)
    assert sorted(row["id"] for row in observation.failing_rows) == failing_ids
    assert all(
        set(row) == {"id", "order_id", "channel", "amount", "currency"}
        for row in observation.failing_rows
    )


def test_compiler_binds_list_values_and_regex_patterns() -> None:
    accepted = compile_rule(DATASET, CASES[2][0])
    regex = compile_rule(DATASET, CASES[4][0])

    assert "seller's app" not in accepted.sql
    assert accepted.params["value_1"] == "seller's app"
    assert "^[A-Z]{3}$" not in regex.sql
    assert regex.params["pattern"] == "^[A-Z]{3}$"


def test_samples_stop_at_twenty_without_truncating_the_observation(
    warehouse: DuckDBWarehouse,
) -> None:
    warehouse.execute(
        "INSERT INTO staging.orders SELECT i, NULL, NULL, NULL, NULL FROM range(40) t(i)"
    )
    compiled = compile_rule(DATASET, NotNullRule(id="nulls", type="not_null", column="order_id"))

    observation = compiled.evaluate(warehouse)

    assert compiled.threshold == {"max_failing_rows": 0}
    assert observation.observed_value == 42
    assert len(observation.failing_rows) == 20
    assert all(row["order_id"] is None for row in observation.failing_rows)


def test_passing_rules_and_empty_row_count_have_no_sample(warehouse: DuckDBWarehouse) -> None:
    exact = compile_rule(DATASET, RowCountRule(id="exact", type="row_count", min=6, max=6))
    upper = compile_rule(DATASET, RangeRule(id="amount", type="range", column="amount", max=101))
    assert exact.threshold == {"min": 6, "max": 6}
    assert exact.evaluate(warehouse) == RuleObservation(6, True, [])
    assert upper.evaluate(warehouse) == RuleObservation(0, True, [])

    warehouse.execute("DELETE FROM staging.orders")
    lower = compile_rule(DATASET, RowCountRule(id="volume", type="row_count", min=1))
    assert lower.evaluate(warehouse) == RuleObservation(0, False, [])


def test_quoted_names_and_sample_columns_that_match_result_labels(tmp_path: Path) -> None:
    dataset = TableRef("staging", "select")
    rule = NotNullRule(id="quoted", type="not_null", column="order")
    with DuckDBWarehouse(tmp_path / "staging.duckdb") as warehouse:
        warehouse.execute("CREATE SCHEMA staging")
        warehouse.execute(
            'CREATE TABLE staging.staging."select" ("order" INT, observed_value INT, passed BOOL)'
        )
        warehouse.execute('INSERT INTO staging.staging."select" VALUES (NULL, 7, TRUE)')
        observation = compile_rule(dataset, rule).evaluate(warehouse)

    assert observation == RuleObservation(
        1, False, [{"order": None, "observed_value": 7, "passed": True}]
    )


def test_rejects_unsupported_rule_types_and_dialects() -> None:
    freshness = FreshnessRule(id="recent", type="freshness", column="created_at", max_lag="1h")
    with pytest.raises(InvalidInputError, match="type 'freshness'"):
        compile_rule(DATASET, freshness)
    with pytest.raises(InvalidInputError, match="dialect 'athena'"):
        compile_rule(DATASET, CASES[0][0], dialect="athena")
