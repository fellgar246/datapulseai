"""Tests for the shared FastAPI dependencies."""

from collections.abc import Callable

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from datapulse_api.deps import DbSession, SettingsDep
from datapulse_api.main import create_app
from datapulse_core.settings import Settings

pytestmark = pytest.mark.unit


def test_endpoints_receive_settings_and_a_session(
    client_for: Callable[..., TestClient], settings: Settings
) -> None:
    app = create_app(settings, health_checks=[])
    router = APIRouter()

    @router.get("/probe")
    def probe(current: SettingsDep, session: DbSession) -> dict[str, object]:
        return {"env": current.env, "session": isinstance(session, Session)}

    app.include_router(router)
    client = client_for(app=app)

    assert client.get("/probe").json() == {"env": "ci", "session": True}
