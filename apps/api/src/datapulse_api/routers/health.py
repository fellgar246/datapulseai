"""Liveness and readiness probes (served without the `/api/v1` prefix)."""

from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from datapulse_api.deps import HealthChecks
from datapulse_api.health import run_checks

__all__ = ["router"]

router = APIRouter(tags=["health"])


class Liveness(BaseModel):
    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    status: Literal["ready", "unavailable"]
    checks: dict[str, str]
    """`ok` or `error: <ExceptionType>` per dependency."""


@router.get("/healthz", summary="The process is alive")
async def healthz() -> Liveness:
    """Always 200 while the process can serve HTTP; it does not touch dependencies."""
    return Liveness()


@router.get(
    "/readyz",
    summary="Every dependency is reachable",
    response_model=Readiness,
    responses={503: {"model": Readiness, "description": "A dependency is unavailable"}},
)
async def readyz(checks: HealthChecks) -> JSONResponse:
    """200 when Postgres and Redis respond, 503 otherwise."""
    results = await run_checks(checks)
    ready = all(result == "ok" for result in results.values())
    report = Readiness(status="ready" if ready else "unavailable", checks=results)
    return JSONResponse(report.model_dump(), status_code=200 if ready else 503)
