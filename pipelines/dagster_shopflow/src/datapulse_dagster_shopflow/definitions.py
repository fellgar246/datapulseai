"""Dagster entry point for ShopFlow."""

from dagster import Definitions, in_process_executor
from dagster_dbt import DbtCliResource

from datapulse_dagster_shopflow import resources
from datapulse_dagster_shopflow.assets.dbt import dbt_project, shopflow_dbt
from datapulse_dagster_shopflow.assets.raw import RAW_ASSETS
from datapulse_dagster_shopflow.hooks import pipeline_metadata_resource
from datapulse_dagster_shopflow.openlineage import openlineage
from datapulse_dagster_shopflow.schedules import (
    domain_event_sensor,
    raw_job,
    shopflow_job,
    simulator_tick_sensor,
)
from datapulse_simulator.entities import Customer, pii_columns

_CUSTOMER_PII = pii_columns(Customer)

defs = Definitions(
    assets=[*RAW_ASSETS, shopflow_dbt],
    jobs=[raw_job, shopflow_job],
    sensors=[simulator_tick_sensor, domain_event_sensor],
    resources={
        "warehouse": resources.warehouse,
        "pipeline_db": resources.pipeline_db,
        "task_queue": resources.task_queue,
        "event_bus": resources.event_bus,
        "openlineage": openlineage,
        "pipeline_metadata": pipeline_metadata_resource(
            {
                ".".join(spec.key.path): spec.description
                for assets in (*RAW_ASSETS, shopflow_dbt)
                for spec in assets.specs
            },
            manifest_path=dbt_project.manifest_path,
            pii_columns={"raw.customers": _CUSTOMER_PII, "staging.stg_customers": _CUSTOMER_PII},
        ),
        "payments_api_url": resources.payments_api_url,
        "landing_dir": resources.landing_dir,
        "simulator_clock": resources.simulator_clock,
        "dbt": DbtCliResource(project_dir=dbt_project),
    },
    executor=in_process_executor,
)
