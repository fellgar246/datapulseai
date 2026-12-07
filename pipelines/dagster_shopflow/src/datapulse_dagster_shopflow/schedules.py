"""Start raw ingestion for each published simulator tick."""

import os

import duckdb
from dagster import (
    AssetSelection,
    DefaultSensorStatus,
    ResourceParam,
    RunRequest,
    SensorEvaluationContext,
    SensorResult,
    SkipReason,
    define_asset_job,  # pyright: ignore[reportUnknownVariableType]
    sensor,  # pyright: ignore[reportUnknownVariableType]
)
from sqlalchemy import Engine

from datapulse_core.db.session import create_session_factory
from datapulse_core.events import EventBus, dispatch_pending_events
from datapulse_dagster_shopflow.assets.dbt import shopflow_dbt
from datapulse_dagster_shopflow.assets.raw import RAW_ASSETS
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG, PipelineMetadata
from datapulse_simulator.clock import TICK, ClockStore

raw_job = define_asset_job("shopflow_raw", selection=AssetSelection.assets(*RAW_ASSETS))
shopflow_job = define_asset_job(
    "shopflow", selection=AssetSelection.assets(*RAW_ASSETS, shopflow_dbt)
)


@sensor(default_status=DefaultSensorStatus.RUNNING)
def domain_event_sensor(
    pipeline_db: ResourceParam[Engine], event_bus: ResourceParam[EventBus]
) -> SkipReason:
    dispatched = dispatch_pending_events(create_session_factory(pipeline_db), event_bus)
    return SkipReason(f"Dispatched {dispatched} domain events.")


@sensor(
    job=shopflow_job,
    default_status=(
        DefaultSensorStatus.STOPPED
        if os.getenv("DATAPULSE_SIM_TICK_SENSOR_ENABLED") == "0"
        else DefaultSensorStatus.RUNNING
    ),
)
def simulator_tick_sensor(
    context: SensorEvaluationContext,
    simulator_clock: ResourceParam[ClockStore],
    pipeline_metadata: ResourceParam[PipelineMetadata],
) -> SensorResult:
    pipeline_metadata.publish_pending()
    try:
        state = simulator_clock.load()
    except duckdb.IOException as exc:
        if "could not set lock" not in str(exc).lower():
            raise
        return SensorResult(skip_reason=SkipReason("The simulator is updating its clock."))

    last_requested = int(context.cursor) if context.cursor is not None else -1
    # current_tick points to the next tick to publish. Catch up through the last completed one.
    if state is None or state.current_tick <= last_requested + 1:
        return SensorResult(skip_reason=SkipReason("No new simulator ticks have been published."))
    return SensorResult(
        run_requests=[
            RunRequest(
                run_key=str(tick),
                tags={
                    "tick": str(tick),
                    PROFILE_AS_OF_TAG: (state.start + (tick + 1) * TICK).isoformat(),
                },
            )
            for tick in range(last_requested + 1, state.current_tick)
        ],
        cursor=str(state.current_tick - 1),
    )
