"""Shared fixtures for API unit tests."""

from collections.abc import Callable, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from datapulse_api.auth import UserRole, create_access_token
from datapulse_api.health import HealthCheck
from datapulse_api.main import create_app
from datapulse_api.routers.sql_assistant import SqlAssistantRunner
from datapulse_core.ids import new_id
from datapulse_core.settings import Settings

# Nothing listens on port 1, so connections fail immediately.
UNREACHABLE_DB = "postgresql+psycopg://datapulse_api:x@127.0.0.1:1/datapulse"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": "ci",
        "db_url": UNREACHABLE_DB,
        "db_agent_url": UNREACHABLE_DB,
        "db_executor_url": UNREACHABLE_DB,
        "db_pipeline_url": UNREACHABLE_DB,
        "redis_url": "redis://127.0.0.1:1/0",
        "jwt_secret": "test-secret",
    }
    values.update(overrides)
    return Settings.model_validate(values)


class StaticCheck:
    """A health check with a fixed outcome."""

    def __init__(self, name: str, error: Exception | None = None) -> None:
        self.name = name
        self.error = error

    async def check(self) -> None:
        if self.error is not None:
            raise self.error


AppFactory = Callable[..., FastAPI]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def client_for(settings: Settings) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def build(
        health_checks: list[HealthCheck] | None = None,
        app: FastAPI | None = None,
        sql_agent: SqlAssistantRunner | None = None,
        role: UserRole | None = "admin",
    ) -> TestClient:
        application = app or create_app(settings, health_checks=health_checks, sql_agent=sql_agent)
        headers: dict[str, str] = {}
        if role is not None:
            token = create_access_token(
                user_id=new_id(),
                email=f"{role}@datapulse.local",
                display_name=f"Test {role}",
                role=role,
                secret=settings.jwt_secret.get_secret_value(),
            )
            headers["Authorization"] = f"Bearer {token}"
        client = TestClient(application, raise_server_exceptions=False, headers=headers)
        client.__enter__()
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.__exit__(None, None, None)
