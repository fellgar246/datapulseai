"""Runtime resources for the ShopFlow code location."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import httpx
from dagster import resource
from sqlalchemy import Engine

from datapulse_core.db.session import create_db_engine
from datapulse_core.errors import ConfigurationError
from datapulse_core.events import EventBus
from datapulse_core.interfaces import TaskQueue, TransactionalWarehouse
from datapulse_core.notifiers import (
    InvestigationQueueNotifier,
    LogNotifier,
    SseNotifier,
    WebhookNotifier,
)
from datapulse_core.queue.arq import ArqTaskQueue
from datapulse_core.queue.redis import RedisTaskQueue
from datapulse_core.settings import load_event_settings, load_shopflow_settings
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_simulator.clock import DuckDBClockStore
from datapulse_simulator.runner import SimulatorSettings

type WarehouseConnection = Callable[[], AbstractContextManager[TransactionalWarehouse]]


@resource
def warehouse() -> WarehouseConnection:
    settings = load_shopflow_settings()
    if settings.warehouse_kind != "duckdb":
        raise ConfigurationError("ShopFlow raw ingestion requires a DuckDB warehouse")
    path = settings.warehouse_path
    path.parent.mkdir(parents=True, exist_ok=True)
    return lambda: DuckDBWarehouse(path)


@resource
def pipeline_db() -> Iterator[Engine]:
    engine = create_db_engine(load_shopflow_settings().db_pipeline_url)
    try:
        yield engine
    finally:
        engine.dispose()


@resource
def task_queue() -> TaskQueue:
    return RedisTaskQueue(str(load_shopflow_settings().redis_url))


@resource
def event_bus() -> Iterator[EventBus]:
    webhook = load_event_settings().event_webhook_url
    redis_url = str(load_shopflow_settings().redis_url)
    queue_notifier = InvestigationQueueNotifier(ArqTaskQueue(redis_url))
    sse_notifier = SseNotifier(redis_url)
    logger = LogNotifier()
    if webhook is None:
        yield EventBus([logger, sse_notifier], required=[queue_notifier])
        return
    with httpx.Client() as client:
        yield EventBus(
            [logger, sse_notifier, WebhookNotifier(webhook.get_secret_value(), client)],
            required=[queue_notifier],
        )


@resource
def payments_api_url() -> str:
    return str(load_shopflow_settings().payments_api_url)


@resource
def landing_dir() -> Path:
    return load_shopflow_settings().landing_dir


@resource
def simulator_clock() -> DuckDBClockStore:
    return DuckDBClockStore(SimulatorSettings().state_path)
