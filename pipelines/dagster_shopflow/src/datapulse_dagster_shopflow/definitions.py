"""Dagster entry point for ShopFlow."""

from dagster import Definitions, in_process_executor

from datapulse_dagster_shopflow import resources
from datapulse_dagster_shopflow.assets.raw import RAW_ASSETS
from datapulse_dagster_shopflow.schedules import raw_job, simulator_tick_sensor

defs = Definitions(
    assets=RAW_ASSETS,
    jobs=[raw_job],
    sensors=[simulator_tick_sensor],
    resources={
        "warehouse": resources.warehouse,
        "pipeline_db": resources.pipeline_db,
        "payments_api_url": resources.payments_api_url,
        "landing_dir": resources.landing_dir,
        "simulator_clock": resources.simulator_clock,
    },
    executor=in_process_executor,
)
