"""Integration tests for POST /api/v1/incidents/{id}/investigate."""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from datapulse_api.auth import create_access_token
from datapulse_api.main import create_app
from datapulse_core.db.tables import Incident
from datapulse_core.ids import new_id
from datapulse_core.queue.arq import INVESTIGATE_INCIDENT_TASK, TRIAGE_INCIDENT_TASK
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


class RecordingQueue:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        self.enqueued.append((task_name, dict(payload)))
        return f"task-{len(self.enqueued)}"


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def api_client(migrated: Database) -> Iterator[tuple[TestClient, RecordingQueue]]:
    queue = RecordingQueue()
    settings = Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "test-secret",
        }
    )
    token = create_access_token(
        user_id=new_id(),
        email="engineer@datapulse.local",
        display_name="Test Engineer",
        role="engineer",
        secret=settings.jwt_secret.get_secret_value(),
    )
    with TestClient(
        create_app(settings, health_checks=[], task_queue=queue),
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        yield client, queue


def _create_incident(engine: Engine, status: str) -> UUID:
    with Session(engine) as session, session.begin():
        incident = Incident(
            title="Test incident",
            status=status,
            severity="high",
            candidate_root_node="raw.orders",
            detected_at=datetime.now(UTC),
        )
        session.add(incident)
        session.flush()
        return incident.id


def test_post_investigate_enqueues_triage_for_open_incident(
    api_engine: Engine, api_client: tuple[TestClient, RecordingQueue]
) -> None:
    client, queue = api_client
    incident_id = _create_incident(api_engine, "open")

    response = client.post(f"/api/v1/incidents/{incident_id}/investigate")

    assert response.status_code == 202
    body = response.json()
    assert body["incident_id"] == str(incident_id)
    assert body["task_name"] == TRIAGE_INCIDENT_TASK
    assert body["task_id"] == "task-1"
    assert queue.enqueued == [(TRIAGE_INCIDENT_TASK, {"incident_id": str(incident_id)})]


def test_post_investigate_enqueues_rca_for_investigating_and_reopens_rejected(
    api_engine: Engine, api_client: tuple[TestClient, RecordingQueue]
) -> None:
    client, queue = api_client
    inv_id = _create_incident(api_engine, "investigating")
    rej_id = _create_incident(api_engine, "rejected")

    first = client.post(f"/api/v1/incidents/{inv_id}/investigate")
    second = client.post(f"/api/v1/incidents/{rej_id}/investigate")

    assert first.status_code == 202
    assert first.json()["task_name"] == INVESTIGATE_INCIDENT_TASK
    assert second.status_code == 202
    assert second.json()["task_name"] == INVESTIGATE_INCIDENT_TASK
    assert second.json()["status"] == "investigating"
    assert queue.enqueued == [
        (INVESTIGATE_INCIDENT_TASK, {"incident_id": str(inv_id)}),
        (INVESTIGATE_INCIDENT_TASK, {"incident_id": str(rej_id)}),
    ]

    with Session(api_engine) as session:
        refreshed = session.get(Incident, rej_id)
        assert refreshed is not None
        assert refreshed.status == "investigating"


def test_post_investigate_returns_404_and_409_for_invalid_cases(
    api_engine: Engine, api_client: tuple[TestClient, RecordingQueue]
) -> None:
    client, queue = api_client
    resolved_id = _create_incident(api_engine, "resolved")

    missing = client.post(f"/api/v1/incidents/{new_id()}/investigate")
    resolved = client.post(f"/api/v1/incidents/{resolved_id}/investigate")

    assert missing.status_code == 404
    assert resolved.status_code == 409
    assert queue.enqueued == []
