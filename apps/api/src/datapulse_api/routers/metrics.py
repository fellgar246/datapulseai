"""Prometheus scrape endpoint for the internal network."""

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse

from datapulse_api.deps import DbSession
from datapulse_core.metrics import render_metrics

router = APIRouter(tags=["metrics"])


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(session: DbSession) -> PlainTextResponse:
    """Expose the persisted pipeline and incident metrics."""
    return PlainTextResponse(
        render_metrics(session),
        media_type="text/plain; version=0.0.4",
    )
