"""Incremental assets for the four ShopFlow raw tables."""

from datetime import UTC, datetime
from pathlib import Path

import httpx
from dagster import AssetExecutionContext, MaterializeResult, ResourceParam, asset
from sqlalchemy import Engine

from datapulse_core.interfaces import Source
from datapulse_dagster_shopflow.hooks import PROFILE_AS_OF_TAG, Materialization, PipelineMetadata
from datapulse_dagster_shopflow.openlineage import OpenLineageEmitter
from datapulse_dagster_shopflow.resources import WarehouseConnection
from datapulse_ingestion.contracts import (
    CustomerContract,
    OrderContract,
    PaymentContract,
    ProductContract,
)
from datapulse_ingestion.contracts.validation import ContractReport
from datapulse_ingestion.sources import CsvSource, PostgresSource, RestSource
from datapulse_ingestion.writer import RawWriter, RawWriteResult


def _load(
    context: AssetExecutionContext,
    warehouse: WarehouseConnection,
    pipeline_metadata: PipelineMetadata,
    openlineage: OpenLineageEmitter,
    source: Source,
) -> MaterializeResult[None]:
    dataset = ".".join(context.asset_key.path)
    with openlineage.materialization(dataset):
        started_at = datetime.now(UTC)
        run_id = context.run.run_id
        tick = context.run.tags.get("tick")
        tick_number = int(tick) if tick is not None else None
        profile_as_of = context.run.tags.get(PROFILE_AS_OF_TAG)
        report = ContractReport(
            source.contract(), pipeline_metadata.contract_policy(dataset), run_id
        )
        table = context.asset_key.path[-1]
        try:
            result = _write(warehouse, source, table, report)
        except Exception:
            pipeline_metadata.complete(
                Materialization(
                    dataset, run_id, tick_number, started_at, datetime.now(UTC), "failed"
                ),
                report,
            )
            raise
        pipeline_metadata.complete(
            Materialization(
                dataset,
                run_id,
                tick_number,
                started_at,
                datetime.now(UTC),
                "succeeded",
                result.rows_written,
                profile_as_of=datetime.fromisoformat(profile_as_of) if profile_as_of else None,
            ),
            report,
        )
    return MaterializeResult[None](
        metadata={"rows_written": result.rows_written, "schema_hash": result.schema_hash},
        value=None,
    )


def _write(
    warehouse: WarehouseConnection, source: Source, dataset: str, report: ContractReport
) -> RawWriteResult:
    with warehouse() as connection:
        since = RawWriter(connection).watermark(dataset, source.name)

    batches = source.extract(since, report.run_id)
    if not isinstance(source, CsvSource):
        with warehouse() as connection:
            return RawWriter(connection).write_batches(dataset, batches, contract=report)

    # CSV marks a file when its iterator resumes after the last batch. Commit before resuming.
    rows_written = 0
    digest = None
    for batch in batches:
        with warehouse() as connection:
            result = RawWriter(connection).write_batches(dataset, (batch,), contract=report)
        rows_written += result.rows_written
        digest = result.schema_hash or digest
    return RawWriteResult(rows_written, digest)


@asset(key_prefix="raw", group_name="raw")
def orders(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_metadata: ResourceParam[PipelineMetadata],
    openlineage: ResourceParam[OpenLineageEmitter],
    pipeline_db: ResourceParam[Engine],
) -> MaterializeResult[None]:
    source = PostgresSource(pipeline_db, "shopflow_src.orders", contract=OrderContract)
    return _load(context, warehouse, pipeline_metadata, openlineage, source)


@asset(key_prefix="raw", group_name="raw")
def customers(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_metadata: ResourceParam[PipelineMetadata],
    openlineage: ResourceParam[OpenLineageEmitter],
    pipeline_db: ResourceParam[Engine],
) -> MaterializeResult[None]:
    source = PostgresSource(pipeline_db, "shopflow_src.customers", contract=CustomerContract)
    return _load(context, warehouse, pipeline_metadata, openlineage, source)


@asset(key_prefix="raw", group_name="raw")
def products(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_metadata: ResourceParam[PipelineMetadata],
    openlineage: ResourceParam[OpenLineageEmitter],
    landing_dir: ResourceParam[Path],
) -> MaterializeResult[None]:
    source = CsvSource(landing_dir / "products", contract=ProductContract, stable_batch_ids=True)
    return _load(context, warehouse, pipeline_metadata, openlineage, source)


@asset(key_prefix="raw", group_name="raw")
def payments(
    context: AssetExecutionContext,
    warehouse: ResourceParam[WarehouseConnection],
    pipeline_metadata: ResourceParam[PipelineMetadata],
    openlineage: ResourceParam[OpenLineageEmitter],
    payments_api_url: ResourceParam[str | httpx.Client],
) -> MaterializeResult[None]:
    return _load(
        context,
        warehouse,
        pipeline_metadata,
        openlineage,
        RestSource(payments_api_url, contract=PaymentContract),
    )


RAW_ASSETS = (orders, customers, products, payments)
