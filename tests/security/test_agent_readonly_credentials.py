"""Security tests verifying agent credentials cannot write to Postgres metadata or DuckDB."""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_core.errors import InvalidInputError, WarehouseError
from datapulse_core.ids import new_id
from datapulse_core.testing.postgres import Database
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

pytestmark = pytest.mark.integration


def test_agent_postgres_role_is_strictly_read_only(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_agent")
    try:
        with engine.connect() as conn:
            ro = conn.execute(text("SHOW default_transaction_read_only")).scalar_one()
            assert ro == "on"

            write_statements = [
                (
                    "INSERT INTO incidents (id, title, status, severity, detected_at) "
                    "VALUES (:id, 'tamper', 'open', 'low', now())",
                    {"id": new_id()},
                ),
                ("UPDATE incidents SET status = 'resolved'", {}),
                ("DELETE FROM incidents", {}),
                ("UPDATE remediation_plans SET status = 'approved'", {}),
                ("DELETE FROM approvals", {}),
                ("DELETE FROM quality_rules", {}),
                (
                    "INSERT INTO audit_log (id, actor, action, resource_type, resource_id) "
                    "VALUES (:id, 'agent', 'forge', 'plan', '1')",
                    {"id": new_id()},
                ),
            ]
            for sql, params in write_statements:
                with pytest.raises(DBAPIError):
                    conn.execute(text(sql), params)
                conn.rollback()
    finally:
        engine.dispose()


def test_agent_warehouse_connection_and_sql_guardrails_block_all_writes(tmp_path: Path) -> None:
    wh_path = tmp_path / "readonly.duckdb"
    setup = DuckDBWarehouse(wh_path)
    setup.execute("CREATE SCHEMA IF NOT EXISTS raw")
    setup.execute("CREATE TABLE raw.orders (order_id INTEGER, amount DOUBLE)")
    setup.execute("INSERT INTO raw.orders VALUES (1, 100.0), (2, 200.0)")
    before_rows = setup.query("SELECT * FROM raw.orders ORDER BY order_id").rows
    setup.close()

    # 1. Direct DuckDBWarehouse.for_agent() rejects every mutating statement at the DB layer.
    agent_wh = DuckDBWarehouse.for_agent(wh_path)
    try:
        for stmt in (
            "INSERT INTO raw.orders VALUES (3, 300.0)",
            "UPDATE raw.orders SET amount = 0",
            "DELETE FROM raw.orders",
            "DROP TABLE raw.orders",
            "CREATE TABLE raw.evil (x INTEGER)",
            f"COPY raw.orders TO '{tmp_path / 'leak.csv'}'",
        ):
            with pytest.raises(WarehouseError):
                agent_wh.execute(stmt)
    finally:
        agent_wh.close()

    # 2. AgentSqlReader guardrails reject every write, DDL, or stacked query before execution.
    reader = AgentSqlReader(lambda: DuckDBWarehouse.for_agent(wh_path))
    for bad_sql in (
        "DELETE FROM raw.orders",
        "UPDATE raw.orders SET amount = 0",
        "DROP TABLE raw.orders",
        "SELECT 1; DROP TABLE raw.orders",
        "PRAGMA database_list",
        "SELECT * FROM read_csv('/etc/passwd')",
    ):
        with pytest.raises(InvalidInputError):
            reader.query(bad_sql)

    # 3. Verify warehouse contents are untouched.
    check = DuckDBWarehouse(wh_path)
    try:
        assert check.query("SELECT * FROM raw.orders ORDER BY order_id").rows == before_rows
    finally:
        check.close()
