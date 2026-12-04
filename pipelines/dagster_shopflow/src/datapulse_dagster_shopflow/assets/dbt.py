"""Expose the ShopFlow dbt project as Dagster assets."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from dagster import (
    AssetCheckEvaluation,
    AssetCheckResult,
    AssetExecutionContext,
    AssetMaterialization,
    AssetObservation,
    Output,
    ResourceParam,
)
from dagster_dbt import DbtCliResource, DbtProject, dbt_assets

from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import TableRef
from datapulse_core.schema import schema_hash
from datapulse_core.settings import load_shopflow_settings
from datapulse_dagster_shopflow.hooks import Materialization, PipelineMetadata
from datapulse_dagster_shopflow.resources import WarehouseConnection
from datapulse_simulator.faults.models import fault_project
from datapulse_simulator.runner import SimulatorSettings

project_dir = Path(__file__).resolve().parents[4] / "dbt_shopflow"
if not project_dir.is_dir():
    # A non-editable Dagster install can load the project from the repository root.
    project_dir = Path.cwd() / "pipelines" / "dbt_shopflow"

dbt_project = DbtProject(project_dir=project_dir)
if dbt_project.manifest_path.exists():
    dbt_project.prepare_if_dev()
else:
    dbt_project.preparer.prepare(dbt_project)

type DbtEvent = (
    Output[object]
    | AssetCheckResult
    | AssetCheckEvaluation
    | AssetMaterialization
    | AssetObservation
)


@dbt_assets(manifest=dbt_project.manifest_path)
def shopflow_dbt(
    context: AssetExecutionContext,
    dbt: DbtCliResource,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_metadata: ResourceParam[PipelineMetadata],
) -> Iterator[DbtEvent]:
    settings = load_shopflow_settings()
    if settings.warehouse_kind != "duckdb":
        raise ConfigurationError("ShopFlow dbt transformations require a DuckDB warehouse")
    tick_tag = context.run.tags.get("tick")
    tick = int(tick_tag) if tick_tag is not None else None
    revision = fault_project(SimulatorSettings().state_path, tick)
    if revision is not None:
        dbt = DbtCliResource(
            project_dir=revision,
            profiles_dir=revision,
            dbt_executable=dbt.dbt_executable,
            global_config_flags=dbt.global_config_flags,
        )
    # dbt runs from its project directory and needs the same file opened by the raw assets.
    variables = json.dumps({"warehouse_path": str(settings.warehouse_path.resolve())})
    invocation = dbt.cli(["build", "--vars", variables], context=context, raise_on_error=False)
    events = list(cast(Iterator[DbtEvent], invocation.stream()))  # pyright: ignore[reportUnknownMemberType]
    # Wait for dbt to release DuckDB before reading the counts and schemas it produced.
    error = invocation.get_error()
    if (invocation.target_path / "run_results.json").is_file():
        _track_models(
            context,
            warehouse,
            pipeline_metadata,
            invocation.get_artifact("run_results.json")["results"],
            tick,
        )
    yield from events
    if error is not None:
        raise error


def _track_models(
    context: AssetExecutionContext,
    warehouse: WarehouseConnection,
    pipeline_metadata: PipelineMetadata,
    results: list[dict[str, Any]],
    tick: int | None,
) -> None:
    models = {
        f"model.{dbt_project.name}.{key.path[-1]}": TableRef.parse(".".join(key.path))
        for key in context.selected_asset_keys
    }
    outcomes: list[Materialization] = []
    with warehouse() as connection:
        catalog = str(connection.query("select current_database()").rows[0][0]).replace('"', '""')
        for result in results:
            table = models.get(result["unique_id"])
            status = result["status"]
            if table is None or status not in ("success", "error"):
                continue
            timing = next((item for item in result["timing"] if item["name"] == "execute"), None)
            finished_at = (
                datetime.fromisoformat(timing["completed_at"]) if timing else datetime.now(UTC)
            )
            started_at = finished_at - timedelta(seconds=result["execution_time"])
            rows = digest = None
            if status == "success":
                rows = int(
                    connection.query(f'select count(*) from "{catalog}".{table.qualified}').rows[0][
                        0
                    ]
                )
                digest = schema_hash(
                    (col.name, col.data_type) for col in connection.get_schema(table)
                )
            outcomes.append(
                Materialization(
                    table.qualified,
                    context.run.run_id,
                    tick,
                    started_at,
                    finished_at,
                    "succeeded" if status == "success" else "failed",
                    rows,
                    digest,
                )
            )
    for outcome in outcomes:
        pipeline_metadata.complete(outcome)
