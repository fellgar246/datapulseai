"""Exercise metadata reads through the API role against migrated PostgreSQL."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from datapulse_api.auth import create_access_token
from datapulse_api.main import create_app
from datapulse_api.pagination import encode_cursor
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    DatasetColumn,
    Incident,
    IncidentEvent,
    PipelineRun,
    Profile,
    QualityRule,
    RemediationPlan,
)
from datapulse_core.ids import new_id
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration

BASE = datetime(2026, 1, 10, tzinfo=UTC)
LATEST = BASE + timedelta(hours=1)


@dataclass(frozen=True)
class ReadData:
    dataset: UUID
    run: UUID
    incident: UUID
    checks: tuple[UUID, UUID, UUID]
    anomaly: UUID
    profiles: tuple[UUID, UUID, UUID]
    events: tuple[UUID, UUID, UUID]


@pytest.fixture(scope="module")
def read_api(database: Database) -> Iterator[tuple[TestClient, ReadData]]:
    command.upgrade(database.alembic_config(), "head")
    engine = database.admin_engine()
    try:
        with Session(engine) as session, session.begin():
            data = _seed_observations(session)
        settings = Settings.model_validate(
            {
                "env": "ci",
                "db_url": database.url_for("datapulse_api"),
                "db_agent_url": database.url_for("datapulse_agent"),
                "db_executor_url": database.url_for("datapulse_executor"),
                "db_pipeline_url": database.url_for("datapulse_pipeline"),
                "redis_url": "redis://127.0.0.1:1/0",
                "jwt_secret": "test-secret",
            }
        )
        token = create_access_token(
            user_id=new_id(),
            email="viewer@datapulse.local",
            display_name="Test Viewer",
            role="viewer",
            secret=settings.jwt_secret.get_secret_value(),
        )
        with TestClient(
            create_app(settings, health_checks=[]),
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            yield client, data
    finally:
        engine.dispose()


def _seed_observations(session: Session) -> ReadData:
    orders = Dataset(
        node_id="raw.read_orders", layer="raw", name="read_orders", freshness_sla_seconds=90
    )
    legacy = Dataset(node_id="staging.read_legacy", layer="staging", name="read_legacy")
    delayed = Dataset(
        node_id="raw.read_delay", layer="raw", name="read_delay", freshness_sla_seconds=10
    )
    session.add_all([orders, legacy, delayed])
    session.flush()
    session.add_all(
        [
            DatasetColumn(
                dataset_id=orders.id,
                name="amount",
                data_type="text",
                ordinal=2,
                is_pii=True,
                description="Managed amount",
            ),
            DatasetColumn(dataset_id=legacy.id, name="code", data_type="text", ordinal=1),
        ]
    )
    old_run = _run(session, orders, BASE, tick=1)
    run = _run(
        session,
        orders,
        LATEST,
        tick=2,
        details={
            "schema_snapshot": [
                {"name": "amount", "data_type": "numeric", "ordinal": 1, "nullable": False}
            ],
            "distribution_samples": {"amount": [123.0]},
        },
    )
    late_run = _run(session, delayed, LATEST, tick=2)
    p1, p2, backfill = new_id(), new_id(), new_id()
    session.add_all(
        [
            Profile(
                id=p1,
                dataset_id=orders.id,
                pipeline_run_id=run.id,
                measured_at=LATEST,
                column_name="amount",
                metric="mean",
                value=40,
            ),
            Profile(
                id=p2,
                dataset_id=orders.id,
                pipeline_run_id=run.id,
                measured_at=LATEST,
                column_name="amount",
                segment="region=MX",
                metric="mean",
                value=45,
            ),
            Profile(
                id=backfill,
                dataset_id=orders.id,
                pipeline_run_id=old_run.id,
                measured_at=BASE,
                column_name="amount",
                metric="mean",
                value=30,
            ),
            Profile(
                dataset_id=delayed.id,
                pipeline_run_id=late_run.id,
                measured_at=LATEST,
                metric="freshness_lag_seconds",
                value=20,
            ),
        ]
    )
    incident = Incident(
        title="Order quality regression",
        severity="high",
        detected_at=LATEST,
        candidate_root_node="source.orders",
        hypothesis={"summary": "Unexpected nulls"},
    )
    rule = QualityRule(
        rule_key="read_orders_amount",
        dataset_id=orders.id,
        rule_type="not_null",
        severity="high",
        origin="yaml",
        definition={},
    )
    session.add_all([incident, rule])
    session.flush()
    old_check, passed, failure = new_id(), new_id(), new_id()
    session.add_all(
        [
            CheckResult(
                id=old_check,
                rule_id=rule.id,
                pipeline_run_id=old_run.id,
                dataset_id=orders.id,
                status="passed",
                severity="high",
                created_at=BASE,
            ),
            CheckResult(
                id=passed,
                rule_id=rule.id,
                pipeline_run_id=run.id,
                dataset_id=orders.id,
                status="passed",
                severity="high",
                created_at=LATEST,
            ),
            CheckResult(
                id=failure,
                rule_id=rule.id,
                pipeline_run_id=run.id,
                dataset_id=orders.id,
                incident_id=incident.id,
                status="failed",
                severity="high",
                observed_value=4,
                failing_rows=[{"private": "sample"}],
                created_at=LATEST,
            ),
        ]
    )
    anomaly = Anomaly(
        dataset_id=orders.id,
        incident_id=incident.id,
        column_name="amount",
        kind="null_rate",
        detector="robust_zscore",
        severity="high",
        score=5,
        threshold=3,
        reference_window={"size": 10},
        explanation="The null rate rose",
        first_run_id=run.id,
        last_run_id=run.id,
        created_at=LATEST,
    )
    session.add_all(
        [
            anomaly,
            RemediationPlan(
                incident_id=incident.id,
                action="rerun",
                target_nodes=[orders.node_id],
                statements=["select 1"],
                rollback=[],
                risk="low",
                requires_approvers=1,
                rationale="Refresh orders",
            ),
        ]
    )
    e1, e2, earlier = new_id(), new_id(), new_id()
    for key, time, kind in (
        (e1, LATEST, "incident.status_changed"),
        (e2, LATEST, "plan.proposed"),
        (earlier, BASE, "incident.opened"),
    ):
        session.add(
            IncidentEvent(
                id=key,
                incident_id=incident.id,
                actor_type="system",
                actor="tester",
                event_type=kind,
                to_status="open",
                payload={},
                created_at=time,
            )
        )
    session.flush()
    return ReadData(
        orders.id,
        run.id,
        incident.id,
        (failure, passed, old_check),
        anomaly.id,
        (backfill, p1, p2),
        (earlier, e1, e2),
    )


def _run(
    session: Session,
    dataset: Dataset,
    finished_at: datetime,
    *,
    tick: int,
    details: dict[str, Any] | None = None,
) -> PipelineRun:
    run = PipelineRun(
        dataset_id=dataset.id,
        asset_key=dataset.node_id,
        external_run_id=f"read-{tick}",
        status="succeeded",
        tick=tick,
        started_at=finished_at - timedelta(minutes=1),
        finished_at=finished_at,
        details=details or {},
    )
    session.add(run)
    session.flush()
    return run


def _get(client: TestClient, path: str, **params: str | int) -> Any:
    response = client.get(f"/api/v1{path}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _page_ids(client: TestClient, path: str, **params: str | int) -> list[UUID]:
    ids: list[UUID] = []
    cursor = None
    for _ in range(10):
        query = params if cursor is None else {**params, "cursor": cursor}
        page = _get(client, path, limit=1, **query)
        assert page["limit"] == 1
        ids.extend(UUID(item["id"]) for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return ids
    pytest.fail(f"pagination did not terminate for {path}")


def test_datasets_and_profile_history(read_api: tuple[TestClient, ReadData]) -> None:
    client, data = read_api
    datasets = _get(client, "/datasets", layer="raw", limit=200)
    assert all(item["layer"] == "raw" for item in datasets["items"])
    health = {item["node_id"]: item["health"] for item in datasets["items"]}
    assert health["raw.read_orders"] == "critical"
    assert health["raw.read_delay"] == "warning"

    detail = _get(client, "/datasets/raw.read_orders")
    assert detail == _get(client, f"/datasets/{data.dataset}")
    assert detail["last_run_id"] == str(data.run)
    assert detail["columns"] == [
        {
            "name": "amount",
            "data_type": "numeric",
            "ordinal": 1,
            "is_nullable": False,
            "is_pii": True,
            "description": "Managed amount",
        }
    ]
    assert detail["latest_profile"]["tick"] == 2
    assert [entry["value"] for entry in detail["latest_profile"]["metrics"]] == [40, 45]
    legacy = _get(client, "/datasets/staging.read_legacy")
    assert legacy["health"] == "unknown"
    assert legacy["latest_profile"] is None
    assert legacy["columns"][0]["name"] == "code"

    path = f"/datasets/{data.dataset}/profiles"
    assert _page_ids(client, path, column="amount", metric="mean") == list(data.profiles)
    assert _page_ids(client, path, **{"from": BASE.isoformat(), "to": LATEST.isoformat()}) == [
        data.profiles[0]
    ]
    assert _page_ids(client, path, segment="region=MX", **{"from": LATEST.isoformat()}) == [
        data.profiles[2]
    ]
    assert _get(client, path, metric="missing")["items"] == []


def test_signals_and_incident_timeline(read_api: tuple[TestClient, ReadData]) -> None:
    client, data = read_api
    assert _page_ids(client, "/checks", dataset="raw.read_orders") == list(data.checks)
    failed = _get(
        client, "/checks", dataset=str(data.dataset), status="failed", since=LATEST.isoformat()
    )["items"]
    assert [item["id"] for item in failed] == [str(data.checks[0])]
    assert failed[0]["rule_key"] == "read_orders_amount"
    assert "failing_rows" not in failed[0]
    assert (
        _get(
            client,
            "/checks",
            dataset=str(data.dataset),
            since=(LATEST + timedelta(seconds=1)).isoformat(),
        )["items"]
        == []
    )
    assert _page_ids(
        client, "/anomalies", dataset="raw.read_orders", kind="null_rate", since=LATEST.isoformat()
    ) == [data.anomaly]
    assert _get(client, "/anomalies", dataset="raw.read_orders", kind="volume")["items"] == []

    items = _get(client, "/incidents", status="open", severity="high", limit=200)["items"]
    assert str(data.incident) in {item["id"] for item in items}
    assert all((item["status"], item["severity"]) == ("open", "high") for item in items)
    path = f"/incidents/{data.incident}"
    detail = _get(client, path)
    assert detail["checks"] == failed
    assert detail["hypothesis"] == {"summary": "Unexpected nulls"}
    assert [item["id"] for item in detail["anomalies"]] == [str(data.anomaly)]
    assert detail["plans"][0]["action"] == "rerun"
    assert "statements" not in detail["plans"][0]
    assert _page_ids(client, f"{path}/events") == list(data.events)


def test_read_errors(read_api: tuple[TestClient, ReadData]) -> None:
    client, data = read_api
    path = f"/datasets/{data.dataset}/profiles"
    for endpoint, params, status in (
        ("/datasets/unknown", {}, 404),
        ("/datasets/unknown/profiles", {}, 404),
        (f"/incidents/{new_id()}", {}, 404),
        (f"/incidents/{new_id()}/events", {}, 404),
        ("/incidents/invalid/events", {}, 422),
        ("/checks", {"limit": "201"}, 422),
        ("/checks", {"since": "2026-01-10T00:00:00"}, 422),
        ("/checks", {"cursor": "invalid"}, 422),
        (path, {"cursor": encode_cursor(data.profiles[0])}, 422),
        (path, {"from": LATEST.isoformat(), "to": BASE.isoformat()}, 422),
    ):
        response = client.get(f"/api/v1{endpoint}", params=params)
        assert response.status_code == status, response.text
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["code"] == {404: "not_found", 422: "invalid_input"}[status]
