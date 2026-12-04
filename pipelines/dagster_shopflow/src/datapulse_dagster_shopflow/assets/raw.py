"""Incremental assets for the four ShopFlow raw tables."""

from pathlib import Path

import httpx
from dagster import AssetExecutionContext, MaterializeResult, ResourceParam, asset
from pydantic import BaseModel
from sqlalchemy import Engine

from datapulse_core.interfaces import Source
from datapulse_dagster_shopflow.resources import WarehouseConnection
from datapulse_ingestion.sources import CsvSource, PostgresSource, RestSource
from datapulse_ingestion.writer import RawWriter, RawWriteResult


def _load(
    context: AssetExecutionContext, warehouse: WarehouseConnection, source: Source
) -> MaterializeResult[None]:
    dataset = context.asset_key.path[-1]
    with warehouse() as connection:
        since = RawWriter(connection).watermark(dataset, source.name)

    batches = source.extract(since, context.run.run_id)
    if isinstance(source, CsvSource):
        # The connector marks a file when the iterator resumes after its final batch.
        # Commit each write before asking for another batch to keep the marker safe.
        rows_written = 0
        digest = None
        for batch in batches:
            with warehouse() as connection:
                batch_result = RawWriter(connection).write_batches(dataset, (batch,))
            rows_written += batch_result.rows_written
            digest = batch_result.schema_hash or digest
        result = RawWriteResult(rows_written, digest)
    else:
        with warehouse() as connection:
            result = RawWriter(connection).write_batches(dataset, batches)

    return MaterializeResult[None](
        metadata={"rows_written": result.rows_written, "schema_hash": result.schema_hash},
        value=None,
    )


# The connectors require a model. Record validation belongs to the source-contract task.
@asset(key_prefix="raw", group_name="raw")
def orders(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_db: ResourceParam[Engine],
) -> MaterializeResult[None]:
    source = PostgresSource(pipeline_db, "shopflow_src.orders", contract=BaseModel)
    return _load(context, warehouse, source)


@asset(key_prefix="raw", group_name="raw")
def customers(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_db: ResourceParam[Engine],
) -> MaterializeResult[None]:
    source = PostgresSource(pipeline_db, "shopflow_src.customers", contract=BaseModel)
    return _load(context, warehouse, source)


@asset(key_prefix="raw", group_name="raw")
def products(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    landing_dir: ResourceParam[Path],
) -> MaterializeResult[None]:
    source = CsvSource(landing_dir / "products", contract=BaseModel, stable_batch_ids=True)
    return _load(context, warehouse, source)


@asset(key_prefix="raw", group_name="raw")
def payments(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    payments_api_url: ResourceParam[str | httpx.Client],
) -> MaterializeResult[None]:
    return _load(context, warehouse, RestSource(payments_api_url, contract=BaseModel))


RAW_ASSETS = (orders, customers, products, payments)
