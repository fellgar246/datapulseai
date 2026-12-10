"""Compose agent warehouse access with the worker's runtime settings."""

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_core.errors import ConfigurationError
from datapulse_core.settings import ShopFlowSettings
from datapulse_core.warehouse.duckdb import DuckDBWarehouse


def build_agent_sql_reader(settings: ShopFlowSettings) -> AgentSqlReader:
    """Provide the worker with the restricted DuckDB reader for agent queries."""
    if settings.warehouse_kind != "duckdb":
        raise ConfigurationError("agent SQL requires the DuckDB warehouse")
    return AgentSqlReader(lambda: DuckDBWarehouse.for_agent(settings.warehouse_path))
