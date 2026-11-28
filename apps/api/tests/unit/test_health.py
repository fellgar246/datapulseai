"""Tests for the liveness and readiness endpoints."""

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from datapulse_api.health import PostgresCheck, RedisCheck, run_checks
from datapulse_api.main import create_app

from .conftest import StaticCheck, make_settings

pytestmark = pytest.mark.unit

ClientFor = Callable[..., TestClient]


def test_healthz_reports_the_process_is_alive(client_for: ClientFor) -> None:
    client = client_for(health_checks=[StaticCheck("postgres", RuntimeError("down"))])

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_is_ready_when_every_dependency_responds(client_for: ClientFor) -> None:
    client = client_for(health_checks=[StaticCheck("postgres"), StaticCheck("redis")])

    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "checks": {"postgres": "ok", "redis": "ok"}}


@pytest.mark.parametrize("failing", ["postgres", "redis"])
def test_readyz_returns_503_when_a_dependency_fails(client_for: ClientFor, failing: str) -> None:
    checks = [
        StaticCheck(name, ConnectionError("refused") if name == failing else None)
        for name in ("postgres", "redis")
    ]
    client = client_for(health_checks=checks)

    response = client.get("/readyz")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"][failing] == "error: ConnectionError"
    assert body["checks"][{"postgres": "redis", "redis": "postgres"}[failing]] == "ok"


def test_readyz_with_real_checks_fails_when_services_are_unreachable() -> None:
    client = TestClient(create_app(make_settings()), raise_server_exceptions=False)

    with client:
        response = client.get("/readyz")

    assert response.status_code == 503
    assert set(response.json()["checks"]) == {"postgres", "redis"}
    assert all(value.startswith("error: ") for value in response.json()["checks"].values())


def test_health_endpoints_are_not_versioned(client_for: ClientFor) -> None:
    client = client_for(health_checks=[])

    assert client.get("/api/v1/healthz").status_code == 404


def test_slow_checks_time_out() -> None:
    import asyncio

    class SlowCheck:
        name = "slow"

        async def check(self) -> None:
            await asyncio.sleep(5)

    results = asyncio.run(run_checks([SlowCheck()], timeout_s=0.05))

    assert results == {"slow": "error: TimeoutError"}


def test_real_checks_expose_their_names() -> None:
    from redis.asyncio import Redis
    from sqlalchemy import create_engine

    engine = create_engine("sqlite+pysqlite:///:memory:")
    postgres = PostgresCheck(engine)
    redis = RedisCheck(Redis.from_url("redis://127.0.0.1:1/0"))

    assert (postgres.name, redis.name) == ("postgres", "redis")
    asyncio_run = __import__("asyncio").run
    asyncio_run(postgres.check())  # sqlite answers `select 1`
    engine.dispose()
