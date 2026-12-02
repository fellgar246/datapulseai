"""Shared fixtures for integration tests that need Postgres with pgvector.

By default a disposable container is started with testcontainers. Set
`DATAPULSE_TEST_POSTGRES_URL` to the owner URL of an existing database instead (CI
uses a service container); that database must have been bootstrapped with
`infra/docker/postgres/init.sql` using the role passwords in `ROLE_PASSWORDS`.
Without Docker and without that variable, tests that use the fixtures are skipped.
"""

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, text

from datapulse_core.testing.postgres import Database

REPO_ROOT = Path(__file__).resolve().parent
INIT_SQL = REPO_ROOT / "infra" / "docker" / "postgres" / "init.sql"
ALEMBIC_INI = REPO_ROOT / "alembic.ini"
POSTGRES_IMAGE = "pgvector/pgvector:pg16"
ADMIN_USER = "datapulse_admin"
ADMIN_PASSWORD = "admin-test"
EXTERNAL_URL_ENV = "DATAPULSE_TEST_POSTGRES_URL"
ROLE_PASSWORDS = {
    "datapulse_api": "api-test",
    "datapulse_agent": "agent-test",
    "datapulse_executor": "executor-test",
    "datapulse_pipeline": "pipeline-test",
    "datapulse_simulator": "simulator-test",
}


def _password_env(role: str) -> str:
    # datapulse_api -> DATAPULSE_DB_API_PASSWORD, as read by init.sql.
    return "DATAPULSE_DB_" + role.removeprefix("datapulse_").upper() + "_PASSWORD"


def _wait_until_accepting_tcp(url: str, timeout_s: float = 30.0) -> None:
    # The image runs init scripts on a socket-only server first; TCP opens only after.
    deadline = time.monotonic() + timeout_s
    engine = create_engine(url)
    try:
        while True:
            try:
                with engine.connect() as connection:
                    connection.execute(text("select 1"))
                return
            except Exception:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def database() -> Iterator[Database]:
    """Provide Postgres once per test session, bootstrapped with the real init script."""
    external_url = os.environ.get(EXTERNAL_URL_ENV)
    if external_url:
        database = Database(external_url, ROLE_PASSWORDS, ALEMBIC_INI)
        _wait_until_accepting_tcp(database.url_for("datapulse_api"))
        yield database
        return

    # Docker Desktop exposes the daemon socket to containers at this path; without
    # it the testcontainers cleanup sidecar cannot mount the socket on macOS.
    os.environ.setdefault("TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE", "/var/run/docker.sock")
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:  # pragma: no cover
        pytest.skip("testcontainers is not installed")

    try:
        # Creating the container object already talks to the Docker daemon.
        container = PostgresContainer(
            POSTGRES_IMAGE,
            username=ADMIN_USER,
            password=ADMIN_PASSWORD,
            dbname="datapulse",
            driver="psycopg",
        )
        for role, password in ROLE_PASSWORDS.items():
            container.with_env(_password_env(role), password)
        container.with_volume_mapping(
            str(INIT_SQL), "/docker-entrypoint-initdb.d/10-init.sql", "ro"
        )
        container.start()
    except Exception as exc:  # pragma: no cover - depends on the host
        pytest.skip(f"Docker is not available: {exc}")

    try:
        database = Database(container.get_connection_url(), ROLE_PASSWORDS, ALEMBIC_INI)
        _wait_until_accepting_tcp(database.url_for("datapulse_api"))
        yield database
    finally:
        container.stop()


@pytest.fixture
def migrated(database: Database) -> Database:
    """Ensure the metadata schema is at the latest revision."""
    command.upgrade(database.alembic_config(), "head")
    return database
