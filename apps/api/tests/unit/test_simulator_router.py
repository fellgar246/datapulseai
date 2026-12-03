"""Tests for the `/api/v1/simulator` endpoints."""

import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from datapulse_api.main import create_app
from datapulse_api.routers.simulator import MAX_TICKS
from datapulse_core.settings import Settings
from datapulse_simulator.runner import InMemoryPublisher, Simulator, SimulatorSettings

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
BASE = "/api/v1/simulator"


@pytest.fixture
def client(settings: Settings, tmp_path: Path, client_for: Callable[..., TestClient]) -> TestClient:
    shutil.copytree(SCENARIOS_DIR, tmp_path / "scenarios")
    simulator = Simulator(
        SimulatorSettings(
            state_path=tmp_path / "sim.duckdb",
            scenarios_dir=tmp_path / "scenarios",
            start=datetime(2026, 1, 5, tzinfo=UTC),
            customers=30,
            products=8,
        ),
        publisher=InMemoryPublisher(),
    )
    return client_for(app=create_app(settings, health_checks=[], simulator_instance=simulator))


def _scenario(body: dict[str, object], scenario_id: str) -> dict[str, object]:
    scenarios = body["scenarios"]
    assert isinstance(scenarios, list)
    return next(s for s in scenarios if s["id"] == scenario_id)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


@pytest.mark.unit
def test_catalog_lists_scenarios_without_their_answers(client: TestClient) -> None:
    response = client.get(f"{BASE}/scenarios")

    assert response.status_code == 200
    body = response.json()
    assert body["clock"] is None
    late = _scenario(body, "late_payments")
    assert late == {
        "id": "late_payments",
        "title": "Payments arrive six hours late",
        "target": "source.payments",
        "mutation": "delay_source",
        "default_window": {"start_tick": 24, "end_tick": 29},
        "state": "inactive",
        "activations": [],
    }
    assert "ground_truth" not in response.text
    assert "root_node" not in response.text


@pytest.mark.unit
def test_activate_tick_and_deactivate(client: TestClient) -> None:
    activated = client.post(f"{BASE}/scenarios/null_customer_fk/activate", json={"start_tick": 1})
    assert activated.status_code == 200
    assert activated.json()["state"] == "scheduled"
    assert activated.json()["activations"] == [{"start_tick": 1, "end_tick": None}]

    ticked = client.post(f"{BASE}/tick", json={"ticks": 3})
    assert ticked.status_code == 200
    ticks = ticked.json()["ticks"]
    assert [t["tick"] for t in ticks] == [0, 1, 2]
    assert [t["faults"] for t in ticks] == [[], ["null_customer_fk"], ["null_customer_fk"]]
    assert ticks[0]["published"]["customers"] == 30
    assert ticks[0]["tick_start"] == "2026-01-05T00:00:00Z"

    deactivated = client.post(f"{BASE}/scenarios/null_customer_fk/deactivate")
    assert deactivated.status_code == 200
    assert deactivated.json()["state"] == "ended"
    assert deactivated.json()["activations"] == [{"start_tick": 1, "end_tick": 2}]

    clock = client.get(f"{BASE}/scenarios").json()["clock"]
    assert clock == {"seed": 42, "start": "2026-01-05T00:00:00Z", "next_tick": 3}


@pytest.mark.unit
def test_activation_without_a_body_uses_the_file_window(client: TestClient) -> None:
    response = client.post(f"{BASE}/scenarios/late_payments/activate")

    assert response.json()["activations"] == [{"start_tick": 24, "end_tick": 29}]


@pytest.mark.unit
def test_tick_defaults_to_one(client: TestClient) -> None:
    assert len(client.post(f"{BASE}/tick").json()["ticks"]) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    ("method", "path", "body", "status", "code"),
    [
        ("post", "/scenarios/nope/activate", None, 404, "not_found"),
        ("post", "/scenarios/late_payments/deactivate", None, 404, "not_found"),
        (
            "post",
            "/scenarios/late_payments/activate",
            {"start_tick": 5, "end_tick": 2},
            422,
            "invalid_input",
        ),
        ("post", "/scenarios/late_payments/activate", {"start_tick": -1}, 422, "invalid_input"),
        ("post", "/tick", {"ticks": 0}, 422, "invalid_input"),
        ("post", "/tick", {"ticks": MAX_TICKS + 1}, 422, "invalid_input"),
    ],
)
def test_errors_are_problem_details(
    client: TestClient,
    method: str,
    path: str,
    body: dict[str, int] | None,
    status: int,
    code: str,
) -> None:
    response = client.request(method, f"{BASE}{path}", json=body)

    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == code


@pytest.mark.unit
def test_activating_twice_is_a_conflict(client: TestClient) -> None:
    client.post(f"{BASE}/scenarios/late_payments/activate")

    response = client.post(f"{BASE}/scenarios/late_payments/activate")

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


@pytest.mark.unit
def test_openapi_documents_the_simulator_routes(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    assert {
        f"{BASE}/scenarios",
        f"{BASE}/scenarios/{{scenario_id}}/activate",
        f"{BASE}/scenarios/{{scenario_id}}/deactivate",
        f"{BASE}/tick",
    } <= set(paths)
