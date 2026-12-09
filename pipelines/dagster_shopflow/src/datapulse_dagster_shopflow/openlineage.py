"""Emit OpenLineage lifecycle events for ShopFlow ingestion attempts."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Literal

import httpx
from dagster import resource

from datapulse_core.ids import new_id
from datapulse_core.logging import get_logger
from datapulse_core.settings import load_openlineage_settings
from datapulse_lineage.ingest.openlineage import RUN_EVENT_SCHEMA, RunEvent

_log = get_logger(__name__)
_NAMESPACE = "datapulse:shopflow"


class OpenLineageEmitter:
    """Send run events to a configured destination or the structured log."""

    def __init__(self, client: httpx.Client | None = None, url: str = "") -> None:
        self._client = client
        self._url = url

    @contextmanager
    def materialization(self, dataset: str) -> Generator[None]:
        """Emit one start and one terminal event with the same run ID."""
        source = "source." + dataset.split(".")[-1]
        event = RunEvent.model_validate(
            {
                "eventType": "START",
                "eventTime": datetime.now(UTC),
                "producer": "urn:datapulse:shopflow:dagster",
                "schemaURL": RUN_EVENT_SCHEMA,
                "run": {"runId": new_id()},
                "job": {"namespace": _NAMESPACE, "name": dataset},
                "inputs": [{"namespace": _NAMESPACE, "name": source}],
                "outputs": [{"namespace": _NAMESPACE, "name": dataset}],
            }
        )
        self._emit(event, "START")
        try:
            yield
        except BaseException:
            self._emit(event, "FAIL")
            raise
        else:
            self._emit(event, "COMPLETE")

    def _emit(self, event: RunEvent, kind: Literal["START", "COMPLETE", "FAIL"]) -> None:
        if kind != "START":
            event = event.model_copy(update={"event_type": kind, "event_time": datetime.now(UTC)})
        payload = event.model_dump(mode="json", by_alias=True, exclude_defaults=True)
        if self._client is None:
            _log.info("openlineage_event", payload=payload)
            return
        try:
            self._client.post(self._url, json=payload).raise_for_status()
        except httpx.HTTPError as exc:
            _log.warning(
                "openlineage_delivery_failed",
                type=kind,
                run_id=str(event.run.run_id),
                job=event.job.name,
                error=type(exc).__name__,
            )


@resource
def openlineage() -> Generator[OpenLineageEmitter]:
    settings = load_openlineage_settings()
    if settings.openlineage_url is None:
        yield OpenLineageEmitter()
        return
    headers: dict[str, str] = {}
    if settings.openlineage_token is not None:
        headers["Authorization"] = f"Bearer {settings.openlineage_token.get_secret_value()}"
    with httpx.Client(headers=headers, timeout=2.0) as client:
        yield OpenLineageEmitter(client, settings.openlineage_url.get_secret_value())
