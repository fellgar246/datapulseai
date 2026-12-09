"""Service-token authentication and OpenLineage request validation."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from datapulse_api.main import create_app
from datapulse_core.settings import Settings
from datapulse_lineage.ingest.openlineage import RUN_EVENT_SCHEMA

pytestmark = pytest.mark.unit

URL = "/api/v1/lineage/events"


def _envelope() -> dict[str, object]:
    return {
        "eventType": "START",
        "eventTime": "2026-12-08T15:00:00Z",
        "producer": "urn:datapulse:shopflow:dagster",
        "schemaURL": RUN_EVENT_SCHEMA,
        "run": {"runId": "6ab45bf3-abf6-4b04-b615-47e44cf289bd"},
        "job": {"namespace": "pipeline", "name": "raw.orders"},
    }


def test_endpoint_requires_a_service_token(
    client_for: Callable[..., TestClient], settings: Settings
) -> None:
    disabled = settings.model_copy(update={"openlineage_token": None})
    response = client_for(app=create_app(disabled)).post(URL, json=_envelope())
    assert response.status_code == 503
    assert response.json()["code"] == "dependency_unavailable"

    enabled = settings.model_copy(update={"openlineage_token": SecretStr("pipeline-fixture")})
    client = client_for(app=create_app(enabled))
    for headers in ({}, {"Authorization": "Basic fixture"}, {"Authorization": "Bearer wrong"}):
        rejected = client.post(URL, headers=headers, json=_envelope())
        assert rejected.status_code == 401
        assert rejected.headers["www-authenticate"] == "Bearer"
        assert rejected.json()["code"] == "unauthorized"
    operation = client.get("/openapi.json").json()["paths"][URL]["post"]
    assert operation["security"] == [{"OpenLineagePipeline": []}]
    assert "204" in operation["responses"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("eventType", "UNKNOWN"),
        ("eventTime", "2026-12-08T15:00:00"),
        ("eventTime", 1796742000),
        ("eventTime", "1796742000"),
        ("producer", "not a URI"),
        ("schemaURL", "schema.json"),
        ("job", {"name": "orders"}),
        ("run", {"runId": "not-a-uuid"}),
        ("inputs", [{"namespace": "input"}]),
        ("inputs", [{"namespace": "input", "name": "shopflow..orders"}]),
        ("outputs", [{"namespace": "warehouse", "name": "raw.orders", "facets": {"f": []}}]),
        ("outputs", [{"namespace": "warehouse", "name": "marts.orders"}]),
    ],
)
def test_rejects_invalid_openlineage_events(
    key: str, value: object, client_for: Callable[..., TestClient], settings: Settings
) -> None:
    enabled = settings.model_copy(update={"openlineage_token": SecretStr("pipeline-fixture")})
    response = client_for(app=create_app(enabled)).post(
        URL, json={**_envelope(), key: value}, headers={"Authorization": "Bearer pipeline-fixture"}
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_input"
