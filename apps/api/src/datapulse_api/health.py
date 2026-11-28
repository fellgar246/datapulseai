"""Dependency checks used by the readiness endpoint."""

import asyncio
from collections.abc import Sequence
from typing import Protocol

from redis.asyncio import Redis
from sqlalchemy import Engine, text

from datapulse_core.logging import get_logger

__all__ = ["HealthCheck", "PostgresCheck", "RedisCheck", "run_checks"]

log = get_logger(__name__)


class HealthCheck(Protocol):
    """A dependency the API needs to serve requests."""

    name: str

    async def check(self) -> None:
        """Return if the dependency is usable; raise otherwise."""
        ...


class PostgresCheck:
    """Runs `select 1` against the metadata store."""

    name = "postgres"

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def check(self) -> None:
        await asyncio.to_thread(self._ping)

    def _ping(self) -> None:
        with self._engine.connect() as connection:
            connection.execute(text("select 1"))


class RedisCheck:
    """Sends `PING` to the task queue's Redis."""

    name = "redis"

    def __init__(self, client: Redis) -> None:
        self._client = client

    async def check(self) -> None:
        await self._client.ping()  # pyright: ignore[reportUnknownMemberType]


async def run_checks(checks: Sequence[HealthCheck], *, timeout_s: float = 2.0) -> dict[str, str]:
    """Run every check concurrently and report `ok` or `error: <ExceptionType>` for each.

    Only the exception type is reported so responses never leak hosts or credentials;
    the full error is logged.
    """

    async def run_one(check: HealthCheck) -> tuple[str, str]:
        try:
            await asyncio.wait_for(check.check(), timeout=timeout_s)
        except Exception as exc:
            log.warning("health_check_failed", check=check.name, error=repr(exc))
            return check.name, f"error: {type(exc).__name__}"
        return check.name, "ok"

    results = await asyncio.gather(*(run_one(check) for check in checks))
    return dict(results)
