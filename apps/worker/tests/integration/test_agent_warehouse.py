"""Run guarded reads through the worker and a real restricted DuckDB connection."""

from pathlib import Path

import pytest

from datapulse_agents.guardrails.sql import AgentSqlReader
from datapulse_core.errors import ConfigurationError, DependencyUnavailableError, InvalidInputError
from datapulse_core.settings import ShopFlowSettings
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_worker.warehouse import build_agent_sql_reader

pytestmark = pytest.mark.integration


@pytest.fixture
def warehouse_path(tmp_path: Path) -> Path:
    path = tmp_path / "shopflow.duckdb"
    with DuckDBWarehouse(path) as warehouse:
        warehouse.execute("CREATE SCHEMA raw")
        warehouse.execute("CREATE SCHEMA staging")
        warehouse.execute("CREATE SCHEMA sim")
        warehouse.execute("CREATE TABLE raw.orders AS SELECT range AS id FROM range(350)")
        warehouse.execute("CREATE TABLE sim.orders AS SELECT 800 AS id")
        warehouse.execute("CREATE VIEW staging.orders AS SELECT * FROM raw.orders")
        warehouse.execute("CREATE VIEW staging.hidden_orders AS SELECT * FROM sim.orders")
    return path


def _settings(path: Path, *, warehouse_kind: str = "duckdb") -> ShopFlowSettings:
    return ShopFlowSettings.model_validate(
        {
            "db_pipeline_url": "postgresql://pipeline@localhost/datapulse",
            "warehouse_kind": warehouse_kind,
            "warehouse_path": path,
        }
    )


def test_worker_reads_tables_and_views_and_reports_truncation(warehouse_path: Path) -> None:
    reader = build_agent_sql_reader(_settings(warehouse_path))

    result = reader.query("SELECT id FROM raw.orders ORDER BY id DESC")
    assert result.row_count == 200
    assert result.truncated
    assert result.rows[0] == (349,)
    assert result.rows[-1] == (150,)

    limited = reader.query("SELECT id FROM staging.orders ORDER BY id LIMIT 1")
    assert limited.rows == ((0,),)
    assert not limited.truncated


def test_worker_resolves_schema_names_that_collide_with_the_catalog(tmp_path: Path) -> None:
    path = tmp_path / "raw.duckdb"
    with DuckDBWarehouse(path) as warehouse:
        warehouse.execute("CREATE SCHEMA raw")
        warehouse.execute("CREATE TABLE raw.raw.orders AS SELECT 1 AS id")
        warehouse.execute("CREATE TABLE main.orders AS SELECT 900 AS id")

    reader = build_agent_sql_reader(_settings(path))
    assert reader.query("SELECT id FROM raw.orders").rows == ((1,),)


def test_reader_blocks_disallowed_view_dependencies_and_expensive_plans(
    warehouse_path: Path,
) -> None:
    reader = build_agent_sql_reader(_settings(warehouse_path))
    with pytest.raises(InvalidInputError, match="query plan reads outside") as forbidden:
        reader.query("SELECT id FROM staging.hidden_orders")
    assert forbidden.value.context == {"rule": "schema"}

    bounded_reader = AgentSqlReader(
        lambda: DuckDBWarehouse.for_agent(warehouse_path), max_estimated_rows=100
    )
    with pytest.raises(InvalidInputError, match="estimated row budget") as expensive:
        bounded_reader.query("SELECT id FROM raw.orders ORDER BY id DESC LIMIT 1")
    assert expensive.value.context == {"rule": "cost"}


def test_worker_reports_an_unavailable_warehouse_or_unsupported_backend(tmp_path: Path) -> None:
    missing_path = tmp_path / "missing.duckdb"
    with pytest.raises(DependencyUnavailableError, match="could not open"):
        build_agent_sql_reader(_settings(missing_path)).query("SELECT 1")
    assert not missing_path.exists()

    with pytest.raises(ConfigurationError, match="requires the DuckDB warehouse"):
        build_agent_sql_reader(_settings(missing_path, warehouse_kind="athena"))
