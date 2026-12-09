"""Exercise HTTP delivery and logging through the Dagster resource."""

from typing import Any

import httpx
import pytest
from dagster import build_resources
from structlog.testing import capture_logs

from datapulse_dagster_shopflow.openlineage import openlineage
from datapulse_lineage.ingest.openlineage import RunEvent

pytestmark = pytest.mark.unit


def test_configured_resource_attempts_both_events_when_delivery_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATAPULSE_OPENLINEAGE_URL", "http://collector.test/api/v1/lineage/events")
    monkeypatch.setenv("DATAPULSE_OPENLINEAGE_TOKEN", "pipeline-fixture")
    events: list[RunEvent] = []

    def receive(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer pipeline-fixture"
        assert request.url.path == "/api/v1/lineage/events"
        events.append(RunEvent.model_validate_json(request.content))
        return httpx.Response(503 if len(events) == 1 else 204)

    client_type = httpx.Client

    def make_client(**kwargs: Any) -> httpx.Client:
        assert kwargs["timeout"] == 2.0
        return client_type(transport=httpx.MockTransport(receive), **kwargs)

    monkeypatch.setattr("datapulse_dagster_shopflow.openlineage.httpx.Client", make_client)
    with (
        build_resources({"openlineage": openlineage}) as resources,
        capture_logs() as logs,
        resources.openlineage.materialization("raw.orders"),
    ):
        pass
    start, complete = events
    assert (start.event_type, complete.event_type) == ("START", "COMPLETE")
    assert start.run.run_id == complete.run.run_id
    assert [record["event"] for record in logs] == ["openlineage_delivery_failed"]
