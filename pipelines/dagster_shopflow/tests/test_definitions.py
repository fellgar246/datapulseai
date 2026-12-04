from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import copyfile
from unittest.mock import Mock

import pytest
from dagster import AssetKey, DagsterInstance, Definitions, build_sensor_context

from datapulse_dagster_shopflow.definitions import defs
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG, PipelineMetadata
from datapulse_dagster_shopflow.schedules import simulator_tick_sensor
from datapulse_simulator.clock import ClockState, DuckDBClockStore, InMemoryClockStore

pytestmark = pytest.mark.unit

START = datetime(2026, 1, 5, tzinfo=UTC)


def test_definitions_load() -> None:
    Definitions.validate_loadable(defs)
    specs = {
        spec.key.to_user_string(): {dep.asset_key for dep in spec.deps}
        for spec in defs.resolve_all_asset_specs()
    }
    for dataset in ("orders", "customers", "products", "payments"):
        assert specs[f"raw/{dataset}"] == set()
        assert specs[f"staging/stg_{dataset}"] == {AssetKey(["raw", dataset])}
    assert specs["marts/daily_revenue"] == {
        AssetKey(["staging", "stg_orders"]),
        AssetKey(["staging", "stg_payments"]),
    }
    assert specs["marts/customer_ltv"] == {
        AssetKey(["staging", "stg_customers"]),
        AssetKey(["staging", "stg_orders"]),
    }
    assert specs["marts/product_performance"] == {
        AssetKey(["staging", "stg_products"]),
        AssetKey(["staging", "stg_orders"]),
    }
    assert defs.resolve_job_def("shopflow_raw").executor_def.name == "in_process"
    assert defs.resolve_job_def("shopflow").executor_def.name == "in_process"
    assert simulator_tick_sensor.job_name == "shopflow"


def test_instance_limits_concurrent_runs(tmp_path: Path) -> None:
    config = Path(__file__).parents[1] / "dagster.yaml"
    copyfile(config, tmp_path / config.name)
    with DagsterInstance.from_config(str(tmp_path)) as instance:
        queue_config = instance.get_concurrency_config().run_queue_config
        assert queue_config is not None
        assert queue_config.max_concurrent_runs == 1


def test_sensor_queues_every_completed_tick_and_persists_a_cursor(tmp_path: Path) -> None:
    clock = DuckDBClockStore(tmp_path / "sim.duckdb")
    resources = {"simulator_clock": clock, "pipeline_metadata": Mock(spec=PipelineMetadata)}
    with build_sensor_context(resources=resources) as context:
        before_start = simulator_tick_sensor.evaluate_tick(context)
    assert before_start.skip_message
    assert before_start.cursor is None

    clock.save(ClockState(seed=42, start=START, current_tick=1))
    with build_sensor_context(resources=resources) as context:
        initial = simulator_tick_sensor.evaluate_tick(context)
    assert initial.run_requests is not None
    assert [(run.run_key, run.tags["tick"]) for run in initial.run_requests] == [("0", "0")]
    assert (
        initial.run_requests[0].tags[PROFILE_AS_OF_TAG] == (START + timedelta(hours=1)).isoformat()
    )
    assert initial.cursor == "0"

    with build_sensor_context(resources=resources, cursor=initial.cursor) as context:
        repeated = simulator_tick_sensor.evaluate_tick(context)
    assert repeated.skip_message
    assert not repeated.run_requests
    assert repeated.cursor == initial.cursor

    clock.save(ClockState(seed=42, start=START, current_tick=4))
    with build_sensor_context(resources=resources, cursor=initial.cursor) as context:
        later = simulator_tick_sensor.evaluate_tick(context)
    assert later.run_requests is not None
    assert [(run.run_key, run.tags["tick"]) for run in later.run_requests] == [
        ("1", "1"),
        ("2", "2"),
        ("3", "3"),
    ]
    assert later.cursor == "3"

    # If evaluation is repeated before Dagster saves its cursor, the run keys still match.
    with build_sensor_context(resources=resources, cursor=initial.cursor) as context:
        retried = simulator_tick_sensor.evaluate_tick(context)
    assert retried.run_requests == later.run_requests


def test_sensor_skips_a_clock_with_no_completed_ticks() -> None:
    clock = InMemoryClockStore(ClockState(seed=42, start=START))
    resources = {"simulator_clock": clock, "pipeline_metadata": Mock(spec=PipelineMetadata)}
    with build_sensor_context(resources=resources) as context:
        result = simulator_tick_sensor.evaluate_tick(context)
    assert result.skip_message
    assert not result.run_requests
