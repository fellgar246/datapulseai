"""Unit tests for JWT signing, password hashing, and parametrized RBAC enforcement."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from datapulse_api.auth import (
    UserRole,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from datapulse_core.ids import new_id
from datapulse_core.settings import Settings

pytestmark = pytest.mark.unit


def _token_for(settings: Settings, role: UserRole) -> str:
    return create_access_token(
        user_id=new_id(),
        email=f"{role}@datapulse.local",
        display_name=f"Test {role}",
        role=role,
        secret=settings.jwt_secret.get_secret_value(),
    )


def test_password_hashing_and_jwt_roundtrip_and_rejection() -> None:
    hashed = hash_password("s3cr3t-pass!")
    assert hashed.startswith("scrypt$")
    assert verify_password("s3cr3t-pass!", hashed) is True
    assert verify_password("wrong-pass", hashed) is False
    assert verify_password("s3cr3t-pass!", "not-a-valid-hash") is False

    uid = new_id()
    now = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    token = create_access_token(
        user_id=uid,
        email="engineer@datapulse.local",
        display_name="Demo Engineer",
        role="engineer",
        secret="jwt-secret",
        expires_in=600,
        now=now,
    )
    user = decode_access_token(token, secret="jwt-secret", now=now + timedelta(seconds=30))
    assert user.user_id == uid
    assert user.email == "engineer@datapulse.local"
    assert user.role == "engineer"

    with pytest.raises(ValueError, match="signature"):
        decode_access_token(token, secret="wrong-secret", now=now)
    with pytest.raises(ValueError, match="expired"):
        decode_access_token(token, secret="jwt-secret", now=now + timedelta(seconds=601))
    with pytest.raises(ValueError, match="malformed"):
        decode_access_token("only.two", secret="jwt-secret", now=now)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/v1/auth/me", None),
        ("GET", "/api/v1/datasets", None),
        ("GET", f"/api/v1/datasets/{new_id()}", None),
        ("GET", f"/api/v1/datasets/{new_id()}/profiles", None),
        ("GET", "/api/v1/lineage/graph", None),
        ("GET", "/api/v1/lineage/raw.orders/upstream", None),
        ("GET", "/api/v1/lineage/raw.orders/downstream", None),
        ("GET", "/api/v1/lineage/path?source=raw.orders&target=marts.daily_revenue", None),
        ("GET", "/api/v1/lineage/raw.orders/blast-radius", None),
        ("GET", "/api/v1/checks", None),
        ("GET", "/api/v1/anomalies", None),
        ("GET", "/api/v1/incidents", None),
        ("GET", f"/api/v1/incidents/{new_id()}", None),
        ("GET", f"/api/v1/incidents/{new_id()}/events", None),
        ("GET", f"/api/v1/incidents/{new_id()}/stream", None),
        ("POST", f"/api/v1/incidents/{new_id()}/investigate", None),
        ("POST", "/api/v1/sql-assistant/ask", {"question": "total revenue"}),
        ("GET", "/api/v1/simulator/scenarios", None),
        ("POST", "/api/v1/simulator/scenarios/schema_drift_amount/activate", {}),
        ("POST", "/api/v1/simulator/scenarios/schema_drift_amount/deactivate", None),
        ("POST", "/api/v1/simulator/tick", {"ticks": 1}),
    ],
)
def test_every_protected_endpoint_rejects_unauthenticated_requests_with_401(
    client_for: Callable[..., TestClient],
    method: str,
    path: str,
    body: dict[str, object] | None,
) -> None:
    client = client_for(role=None)
    response = client.request(method, path, json=body)
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", f"/api/v1/incidents/{new_id()}/investigate", None),
        ("POST", "/api/v1/sql-assistant/ask", {"question": "total revenue"}),
        ("POST", "/api/v1/simulator/scenarios/schema_drift_amount/activate", {}),
        ("POST", "/api/v1/simulator/scenarios/schema_drift_amount/deactivate", None),
        ("POST", "/api/v1/simulator/tick", {"ticks": 1}),
    ],
)
def test_engineer_endpoints_reject_viewer_role_with_403(
    client_for: Callable[..., TestClient],
    settings: Settings,
    method: str,
    path: str,
    body: dict[str, object] | None,
) -> None:
    client = client_for(role=None)
    viewer_token = _token_for(settings, "viewer")
    response = client.request(
        method,
        path,
        json=body,
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert response.status_code == 403


def test_public_health_and_metrics_do_not_require_auth(
    client_for: Callable[..., TestClient],
) -> None:
    client = client_for(health_checks=[], role=None)
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
    # /metrics queries Postgres (unreachable in unit tests), so it must not return 401/403.
    assert client.get("/metrics").status_code not in (401, 403)
