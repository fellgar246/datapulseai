"""Compose agent warehouse access with the worker's runtime settings."""

import time
from collections.abc import Generator
from contextlib import contextmanager

import duckdb

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.interfaces import Warehouse
from datapulse_core.settings import ShopFlowSettings
from datapulse_core.warehouse.duckdb import DuckDBWarehouse

__all__ = ["build_agent_sql_reader", "sql_dialect", "writable_warehouse"]


def build_agent_sql_reader(settings: ShopFlowSettings) -> AgentSqlReader:
    """Provide the worker with the restricted DuckDB reader for agent queries."""
    if settings.warehouse_kind != "duckdb":
        raise ConfigurationError("agent SQL requires the DuckDB warehouse")
    return AgentSqlReader(lambda: DuckDBWarehouse.for_agent(settings.warehouse_path))


def sql_dialect(settings: ShopFlowSettings) -> str:
    """Return the sqlglot dialect of the configured warehouse."""
    return settings.warehouse_kind


@contextmanager
def writable_warehouse(
    settings: ShopFlowSettings, *, attempts: int = 10, retry_delay_s: float = 1.0
) -> Generator[Warehouse]:
    """Open the warehouse read-write for a sandbox dry-run or an approved execution.

    DuckDB allows one read-write process per file, and the pipelines also write to it,
    so the file is retried for a while before the task is left for a later retry.

    Raises:
        ConfigurationError: If the warehouse is not DuckDB.
        DependencyUnavailableError: If the file stays locked by another process.
    """
    if settings.warehouse_kind != "duckdb":
        raise ConfigurationError("remediation dry-runs and execution require the DuckDB warehouse")
    warehouse: DuckDBWarehouse | None = None
    for attempt in range(1, attempts + 1):
        try:
            warehouse = DuckDBWarehouse(settings.warehouse_path)
            break
        except duckdb.Error as exc:
            if attempt == attempts:
                raise DependencyUnavailableError(
                    "could not open the warehouse for writing",
                    context={"error_type": type(exc).__name__},
                ) from exc
            time.sleep(retry_delay_s)
    assert warehouse is not None
    try:
        yield warehouse
    finally:
        warehouse.close()
