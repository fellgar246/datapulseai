"""Shared helpers for the simulator's private DuckDB file (`sim.duckdb`)."""

import duckdb

__all__ = ["ensure_sim_table", "sim_schema"]


def sim_schema(connection: duckdb.DuckDBPyConnection) -> str:
    """Qualify the schema with the catalog, since the file can also be named `sim`."""
    row = connection.execute("select current_database()").fetchone()
    catalog = '"' + str(row[0] if row else "memory").replace('"', '""') + '"'
    return f"{catalog}.sim"


def ensure_sim_table(connection: duckdb.DuckDBPyConnection, name: str, columns: str) -> str:
    """Create `sim.<name>` with `columns` if needed and return its fully qualified name."""
    schema = sim_schema(connection)
    connection.execute(f"create schema if not exists {schema}")
    table = f"{schema}.{name}"
    connection.execute(f"create table if not exists {table} ({columns})")
    return table
