"""Shared helpers for the simulator's private DuckDB file (`sim.duckdb`)."""

import duckdb

__all__ = ["ensure_sim_table"]


def ensure_sim_table(connection: duckdb.DuckDBPyConnection, name: str, columns: str) -> str:
    """Create `sim.<name>` with `columns` if needed and return its fully qualified name.

    DuckDB names the catalog after the file, so in a file called `sim.duckdb` a bare
    `sim.<name>` is ambiguous; qualifying it with the catalog avoids that.
    """
    row = connection.execute("select current_database()").fetchone()
    catalog = '"' + str(row[0] if row else "memory").replace('"', '""') + '"'
    connection.execute(f"create schema if not exists {catalog}.sim")
    table = f"{catalog}.sim.{name}"
    connection.execute(f"create table if not exists {table} ({columns})")
    return table
