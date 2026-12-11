"""Server-Sent Events (SSE) stream for live incident investigations (REQ-AGT-007)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from time import monotonic
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session, sessionmaker

from datapulse_api.auth import require_role
from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import Incident
from datapulse_core.errors import NotFoundError
from datapulse_core.logging import get_logger
from datapulse_core.notifiers.sse import (
    SseEvent,
    StreamCursor,
    fetch_incident_stream_events,
    incident_stream_channel,
)

__all__ = ["DEFAULT_KEEPALIVE_INTERVAL_S", "DEFAULT_POLL_INTERVAL_S", "router"]

DEFAULT_POLL_INTERVAL_S = 0.25
DEFAULT_KEEPALIVE_INTERVAL_S = 15.0
_BATCH_LIMIT = 200

_logger = get_logger(__name__)

router = APIRouter(
    prefix="/incidents",
    tags=["incidents"],
    dependencies=[Depends(require_role("viewer"))],
)


def _incident_exists(sessions: sessionmaker[Session], incident_id: UUID) -> bool:
    with session_scope(sessions) as session:
        return session.get(Incident, incident_id) is not None


def _fetch_batch(
    sessions: sessionmaker[Session], incident_id: UUID, cursor: StreamCursor
) -> tuple[list[SseEvent], StreamCursor]:
    with session_scope(sessions) as session:
        return fetch_incident_stream_events(session, incident_id, cursor, limit=_BATCH_LIMIT)


@router.get(
    "/{id}/stream",
    summary="Stream incident events and agent investigation steps via SSE",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": (
                "Server-Sent Events (`text/event-stream`) emitting "
                "`incident.status_changed`, `agent.step`, `agent.hypothesis`, "
                "`plan.proposed`, and `plan.executed`."
            ),
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
async def stream_incident(
    id: UUID,
    request: Request,
    last_event_id: Annotated[
        str | None,
        Header(
            alias="Last-Event-ID",
            description="Opaque SSE event ID from a previous stream to resume after.",
        ),
    ] = None,
) -> StreamingResponse:
    """Stream committed events and live agent steps for one incident.

    Subscribes to the incident's Redis Pub/Sub wake-up channel before reading the
    PostgreSQL backlog so the history-to-live transition never drops or duplicates
    events. Reconnect with `Last-Event-ID` to resume after the last received event.
    """
    cursor = StreamCursor.parse(last_event_id)
    sessions = cast(sessionmaker[Session], request.app.state.session_factory)
    if not await run_in_threadpool(_incident_exists, sessions, id):
        raise NotFoundError("incident not found", context={"incident_id": str(id)})

    redis = cast(Redis | None, getattr(request.app.state, "redis", None))
    poll_interval_s = float(
        getattr(request.app.state, "sse_poll_interval_s", DEFAULT_POLL_INTERVAL_S)
    )
    keepalive_interval_s = float(
        getattr(request.app.state, "sse_keepalive_interval_s", DEFAULT_KEEPALIVE_INTERVAL_S)
    )

    async def event_stream() -> AsyncIterator[str]:
        current = cursor
        channel = incident_stream_channel(id)
        pubsub: Any = None
        if redis is not None:
            try:
                # Subscribe BEFORE querying PostgreSQL so no live wake-up is missed
                # during the transition from historical backlog to live tailing.
                pubsub = redis.pubsub()  # pyright: ignore[reportUnknownMemberType]
                await pubsub.subscribe(channel)
            except RedisError as exc:
                _logger.warning(
                    "sse_redis_subscribe_failed",
                    incident_id=str(id),
                    error=type(exc).__name__,
                )
                if pubsub is not None:
                    with suppress(Exception):
                        await pubsub.aclose()
                    pubsub = None

        last_activity = monotonic()
        try:
            while True:
                if await request.is_disconnected():
                    break

                events, current = await run_in_threadpool(_fetch_batch, sessions, id, current)
                if events:
                    for item in events:
                        yield item.format_sse()
                    last_activity = monotonic()
                    if len(events) == _BATCH_LIMIT:
                        continue

                if await request.is_disconnected():
                    break

                await _wait_for_wakeup(pubsub, poll_interval_s)

                if monotonic() - last_activity >= keepalive_interval_s:
                    yield ": keepalive\n\n"
                    last_activity = monotonic()
        except asyncio.CancelledError:
            raise
        finally:
            if pubsub is not None:
                with suppress(Exception):
                    await pubsub.unsubscribe(channel)
                with suppress(Exception):
                    await pubsub.aclose()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _wait_for_wakeup(pubsub: Any, timeout_s: float) -> None:
    """Wait for a Redis Pub/Sub wake-up message or fall back to a short sleep."""
    if pubsub is None:
        await asyncio.sleep(timeout_s)
        return
    try:
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout_s)
        # Drain any queued burst of wake-ups so we run a single DB query per burst.
        while message is not None:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.0)
    except RedisError:
        await asyncio.sleep(timeout_s)
