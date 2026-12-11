"""OpenAPI and authorization contract tests for GET /api/v1/incidents/{id}/stream."""

from collections.abc import Callable

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from datapulse_api.routers import stream as stream_router

pytestmark = pytest.mark.unit


def test_stream_endpoint_is_documented_in_openapi(client_for: Callable[..., TestClient]) -> None:
    response = client_for().get("/openapi.json")
    assert response.status_code == 200
    document = response.json()

    path = "/api/v1/incidents/{id}/stream"
    assert path in document["paths"]
    operation = document["paths"][path]["get"]
    assert "text/event-stream" in operation["responses"]["200"]["content"]

    headers = {
        param["name"]: param for param in operation.get("parameters", []) if param["in"] == "header"
    }
    assert "Last-Event-ID" in headers
    assert headers["Last-Event-ID"]["required"] is False


def test_stream_router_declares_viewer_role() -> None:
    route_deps = [
        dep.dependency.__name__
        for dep in stream_router.router.dependencies
        if dep.dependency is not None
    ]
    assert "require_viewer" in route_deps
    routes = [route for route in stream_router.router.routes if isinstance(route, APIRoute)]
    assert any(
        route.path == "/incidents/{id}/stream" and "GET" in (route.methods or set())
        for route in routes
    )
