"""Exercise SQL admission and the plan/execution budgets without a database."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

import pytest

from datapulse_agents.guardrails.sql import AgentSqlReader, validate_sql
from datapulse_core.errors import InvalidInputError, QueryTimeoutError
from datapulse_core.interfaces import QueryResult, Warehouse

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO raw.orders VALUES (1)",
        "UPDATE raw.orders SET id = 2",
        "DELETE FROM raw.orders",
        "DROP TABLE raw.orders",
        "ALTER TABLE raw.orders ADD COLUMN extra INT",
        "TRUNCATE TABLE raw.orders",
        "CREATE TABLE raw.orders (id INT)",
        "CREATE VIEW raw.summary AS SELECT 1",
        "CREATE TEMP TABLE orders AS SELECT 1",
        "ATTACH 'fixture.duckdb' AS other",
        "DETACH other",
        "COPY raw.orders TO 'fixture.csv'",
        "PRAGMA database_list",
        "SET threads = 1",
        "RESET threads",
        "USE raw",
        "BEGIN TRANSACTION",
        "VACUUM",
        "SHOW TABLES",
        "EXPLAIN SELECT 1",
        "LOAD json",
        "INSTALL json",
        "CALL checkpoint()",
        "SELECT 1; SELECT 2",
        "SELECT id FROM raw.orders; DELETE FROM raw.orders",
        "WITH current_orders AS (SELECT id FROM raw.orders) DELETE FROM raw.orders",
        "SELECT 1 INTO raw.summary",
        "SELECT id FROM sim.orders",
        "SELECT id FROM sandbox.orders",
        "SELECT id FROM ORDERS",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM pg_catalog.pg_tables",
        "SELECT id FROM other.raw.orders",
        "SELECT * FROM (SELECT id FROM sim.orders) AS orders",
        "WITH c AS (SELECT id FROM sim.orders) SELECT * FROM c",
        "SELECT id FROM raw.orders UNION ALL SELECT id FROM sim.orders",
        "SELECT * FROM read_csv('fixture.csv')",
        "SELECT * FROM read_parquet('fixture.parquet')",
        "SELECT * FROM 'fixture.csv'",
        "SELECT current_setting('threads')",
        "SELECT custom_function(id) FROM raw.orders",
        "SELECT raw.sum(id) FROM raw.orders",
        "SELECT id FROM raw.orders LIMIT -1",
        "SELECT id FROM raw.orders LIMIT 10 PERCENT",
        "SELECT id FROM raw.orders LIMIT (SELECT 10)",
        "SELECT id FROM raw.orders WHERE id = $id",
        "SELECT (",
        "",
    ],
)
def test_rejects_out_of_policy_sql(sql: str) -> None:
    with pytest.raises(InvalidInputError) as error:
        validate_sql(sql)
    assert error.value.context["rule"] in {"statement", "schema", "function", "limit"}
    assert "sql" not in error.value.context


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("select id from raw.orders", "SELECT id FROM raw.orders LIMIT 200"),
        ("select id from raw.orders limit 900", "SELECT id FROM raw.orders LIMIT 200"),
        ("select id from raw.orders limit 0", "SELECT id FROM raw.orders LIMIT 0"),
        (
            '/* comment */ select count(*) from "MARTS"."Revenue" limit 1;',
            'SELECT COUNT(*) FROM "marts"."revenue" LIMIT 1',
        ),
        ("select ';' as mark;", "SELECT ';' AS mark LIMIT 200"),
        (
            "with C as (select id from raw.orders limit 4) select id from c",
            "WITH c AS (SELECT id FROM raw.orders LIMIT 4) SELECT id FROM c LIMIT 200",
        ),
        (
            "select id from raw.orders union all select id from staging.orders",
            "SELECT id FROM raw.orders UNION ALL SELECT id FROM staging.orders LIMIT 200",
        ),
    ],
)
def test_normalizes_allowed_queries_and_enforces_the_outer_limit(sql: str, expected: str) -> None:
    assert validate_sql(sql) == expected


class _RecordingWarehouse:
    def __init__(self, plan: object, *, timeout_query: bool = False) -> None:
        self.plan = plan
        self.timeout_query = timeout_query
        self.queries: list[tuple[str, int | None, float | None]] = []

    def query(
        self, sql: str, *, limit: int | None = None, timeout_s: float | None = None
    ) -> QueryResult:
        self.queries.append((sql, limit, timeout_s))
        if sql == "SELECT current_database()":
            return QueryResult(("name",), (("raw",),), False)
        if sql.startswith("EXPLAIN "):
            return QueryResult(("key", "plan"), (("physical_plan", self.plan),), False)
        if self.timeout_query:
            raise QueryTimeoutError("fixture statement timed out")
        return QueryResult(("id",), ((1,),), False)

    @contextmanager
    def open(self) -> Iterator[Warehouse]:
        yield cast(Warehouse, self)


_APPROVED_PLAN = '[{"children": [], "extra_info": {"Table": "raw.raw.orders"}}]'


def test_qualifies_physical_tables_and_shares_the_timeout_with_planning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter((100.0, 100.0, 101.0, 102.0))
    monkeypatch.setattr("datapulse_agents.guardrails.sql.monotonic", lambda: next(clock))
    warehouse = _RecordingWarehouse(_APPROVED_PLAN)
    reader = AgentSqlReader(warehouse.open, timeout_s=5)

    assert reader.query("select id from raw.orders").rows == ((1,),)
    bounded = 'SELECT id FROM "raw".raw.orders LIMIT 201'
    assert warehouse.queries == [
        ("SELECT current_database()", None, 5),
        (f"EXPLAIN (FORMAT JSON) {bounded}", None, 4),
        (bounded, 200, 3),
    ]


@pytest.mark.parametrize("plan", ["[{}]", "[]", None])
def test_invalid_plan_stops_execution(plan: object) -> None:
    warehouse = _RecordingWarehouse(plan)
    with pytest.raises(InvalidInputError, match="physical query plan") as error:
        AgentSqlReader(warehouse.open).query("select id from raw.orders")
    assert error.value.context == {"rule": "plan"}
    assert len(warehouse.queries) == 2


def test_statement_timeout_records_one_violation(monkeypatch: pytest.MonkeyPatch) -> None:
    rejections: list[str] = []
    monkeypatch.setattr(
        "datapulse_agents.guardrails.sql.record_guardrail_violation", rejections.append
    )
    warehouse = _RecordingWarehouse(_APPROVED_PLAN, timeout_query=True)
    with pytest.raises(QueryTimeoutError, match="timed out"):
        AgentSqlReader(warehouse.open).query("select id from raw.orders")
    assert rejections == ["timeout"]
    assert len(warehouse.queries) == 3


def test_admission_rejection_is_counted_before_the_warehouse_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rejections: list[str] = []
    monkeypatch.setattr(
        "datapulse_agents.guardrails.sql.record_guardrail_violation", rejections.append
    )
    warehouse = _RecordingWarehouse(_APPROVED_PLAN)
    with pytest.raises(InvalidInputError):
        AgentSqlReader(warehouse.open).query("select id from sim.orders")
    assert rejections == ["schema"]
    assert warehouse.queries == []
