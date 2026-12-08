"""Metrics route and failure response."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.unit


def test_metrics_requires_metadata_database(client_for: Callable[..., TestClient]) -> None:
    client = client_for()
    response = client.get("/metrics")
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "internal_error"

    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/metrics" not in paths
    assert "text/plain" in paths["/metrics"]["get"]["responses"]["200"]["content"]
