"""Tests for problem+json error responses."""

from collections.abc import Callable

import pytest
from fastapi import APIRouter, FastAPI, Query
from fastapi.testclient import TestClient

from datapulse_api.main import create_app
from datapulse_core.errors import DataPulseError, NotFoundError
from datapulse_core.settings import Settings

pytestmark = pytest.mark.unit

ClientFor = Callable[..., TestClient]
PROBLEM = "application/problem+json"


class InvalidTransitionError(DataPulseError):
    code = "invalid_transition"
    status = 409


def _app_with_routes(settings: Settings) -> FastAPI:
    app = create_app(settings, health_checks=[])
    router = APIRouter()

    @router.get("/missing")
    def missing() -> None:
        raise NotFoundError("Incident not found", context={"incident_id": "inc-1"})

    @router.get("/conflict")
    def conflict() -> None:
        raise InvalidTransitionError("Cannot move from resolved to open")

    @router.get("/crash")
    def crash() -> None:
        raise RuntimeError("secret internals")

    @router.get("/typed")
    def typed(count: int = Query(ge=1)) -> dict[str, int]:
        return {"count": count}

    app.include_router(router, prefix="/api/v1")
    return app


@pytest.fixture
def client(client_for: ClientFor, settings: Settings) -> TestClient:
    return client_for(app=_app_with_routes(settings))


def test_domain_errors_become_problem_details(client: TestClient) -> None:
    response = client.get("/api/v1/missing", headers={"X-Request-ID": "req-123"})

    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM
    assert response.json() == {
        "type": "urn:datapulse:problem:not_found",
        "title": "Not Found",
        "status": 404,
        "detail": "Incident not found",
        "instance": "/api/v1/missing",
        "code": "not_found",
        "context": {"incident_id": "inc-1"},
        "trace_id": "req-123",
    }


def test_custom_domain_errors_keep_their_code_and_status(client: TestClient) -> None:
    response = client.get("/api/v1/conflict")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "invalid_transition"
    assert "context" not in body


def test_validation_errors_are_reported_without_echoing_input(client: TestClient) -> None:
    response = client.get("/api/v1/typed", params={"count": "0"})

    assert response.status_code == 422
    assert response.headers["content-type"] == PROBLEM
    body = response.json()
    assert body["code"] == "invalid_input"
    assert body["errors"] == [
        {
            "loc": ["query", "count"],
            "msg": "Input should be greater than or equal to 1",
            "type": "greater_than_equal",
        }
    ]


def test_unknown_routes_are_problem_details(client: TestClient) -> None:
    response = client.get("/api/v1/nope")

    assert response.status_code == 404
    assert response.headers["content-type"] == PROBLEM
    assert response.json()["code"] == "not_found"


def test_wrong_method_is_a_problem_detail(client: TestClient) -> None:
    response = client.post("/healthz")

    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"


def test_unexpected_errors_hide_internals(client: TestClient) -> None:
    response = client.get("/api/v1/crash")

    assert response.status_code == 500
    assert response.headers["content-type"] == PROBLEM
    body = response.json()
    assert body["code"] == "internal_error"
    assert "secret" not in response.text


def test_responses_carry_a_request_id(client: TestClient) -> None:
    generated = client.get("/healthz")
    echoed = client.get("/healthz", headers={"X-Request-ID": "abc"})

    assert generated.headers["x-request-id"]
    assert echoed.headers["x-request-id"] == "abc"


def test_openapi_document_is_published(client: TestClient) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    document = response.json()
    assert document["info"]["title"] == "DataPulse AI API"
    assert {"/healthz", "/readyz"} <= set(document["paths"])
    assert "503" in document["paths"]["/readyz"]["get"]["responses"]


def test_server_logs_are_routed_through_the_json_handler(settings: Settings) -> None:
    import logging

    logging.getLogger("uvicorn.access").addHandler(logging.StreamHandler())
    create_app(settings, health_checks=[])

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        server_logger = logging.getLogger(name)
        assert server_logger.handlers == []
        assert server_logger.propagate
