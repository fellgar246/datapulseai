"""Integration tests for user seeding, `POST /api/v1/auth/token`, and JWT RBAC."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from scripts.seed_users import DEMO_USERS, seed_demo_users
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from datapulse_api.main import create_app
from datapulse_core.db.tables import User
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


def _settings_for(migrated: Database) -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": "redis://127.0.0.1:1/0",
            "jwt_secret": "integration-jwt-secret",
        }
    )


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


def test_seed_demo_users_and_token_login_for_all_five_roles(
    migrated: Database, api_engine: Engine
) -> None:
    with Session(api_engine) as session:
        first = seed_demo_users(session)
        session.commit()
        second = seed_demo_users(session)
        session.commit()
        assert first == second
        assert len(first) == 5

        stored_emails = set(session.scalars(select(User.email)).all())
        assert {spec.email for spec in DEMO_USERS}.issubset(stored_emails)

    settings = _settings_for(migrated)
    with TestClient(create_app(settings, health_checks=[])) as client:
        for spec in DEMO_USERS:
            login = client.post(
                "/api/v1/auth/token",
                json={"email": spec.email, "password": spec.password},
            )
            assert login.status_code == 200
            body = login.json()
            assert body["token_type"] == "bearer"
            assert body["user"]["email"] == spec.email
            assert body["user"]["role"] == spec.role

            me = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {body['access_token']}"},
            )
            assert me.status_code == 200
            assert me.json()["role"] == spec.role

        # Wrong password -> 401.
        bad_pw = client.post(
            "/api/v1/auth/token",
            json={"email": "viewer@datapulse.local", "password": "wrong-password"},
        )
        assert bad_pw.status_code == 401

        # Viewer JWT cannot call engineer endpoint -> 403.
        viewer_tok = client.post(
            "/api/v1/auth/token",
            json={"email": "viewer@datapulse.local", "password": "viewer-demo-pass"},
        ).json()["access_token"]
        forbidden = client.post(
            "/api/v1/sql-assistant/ask",
            json={"question": "count orders"},
            headers={"Authorization": f"Bearer {viewer_tok}"},
        )
        assert forbidden.status_code == 403

        # Inactive user cannot obtain a token -> 401.
        with Session(api_engine) as session:
            viewer = session.scalar(select(User).where(User.email == "viewer@datapulse.local"))
            assert viewer is not None
            viewer.is_active = False
            session.commit()
        inactive_login = client.post(
            "/api/v1/auth/token",
            json={"email": "viewer@datapulse.local", "password": "viewer-demo-pass"},
        )
        assert inactive_login.status_code == 401
