"""SSE event formatting, durable publication cursor, safe payload projection, and Redis wake-up."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast, get_args
from uuid import UUID

from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy import exists, func, select, text
from sqlalchemy.orm import Session

from datapulse_core.db.tables import AgentRun, AgentStep, IncidentEvent, IncidentStreamEvent
from datapulse_core.errors import InvalidInputError
from datapulse_core.logging import get_logger
from datapulse_core.models import (
    LINEAGE_NODE_ID_PATTERN,
    DomainEvent,
    EvidenceKind,
    RootCauseCategory,
)

__all__ = [
    "INCIDENT_EVENT_SSE_TYPES",
    "SAFE_AGENT_STEP_FIELDS",
    "SSE_EVENT_TYPES",
    "SseEvent",
    "SseEventType",
    "SseNotifier",
    "StreamCursor",
    "fetch_incident_stream_events",
    "incident_stream_channel",
    "publish_incident_stream_events",
]

type SseEventType = Literal[
    "incident.status_changed",
    "agent.step",
    "agent.hypothesis",
    "plan.proposed",
    "plan.executed",
]

SSE_EVENT_TYPES: tuple[SseEventType, ...] = (
    "incident.status_changed",
    "agent.step",
    "agent.hypothesis",
    "plan.proposed",
    "plan.executed",
)
INCIDENT_EVENT_SSE_TYPES: tuple[SseEventType, ...] = (
    "incident.status_changed",
    "agent.hypothesis",
    "plan.proposed",
    "plan.executed",
)

SAFE_AGENT_STEP_FIELDS: frozenset[str] = frozenset(
    {
        "step_id",
        "agent_run_id",
        "agent",
        "position",
        "step_type",
        "name",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "latency_ms",
        "is_verified",
        "tool_calls",
        "result",
        "accepted",
        "valid_evidence_count",
        "invalid_evidence_count",
        "reason",
        "code",
    }
)

_CURSOR_VERSION = "v2"
_STATUS_PAYLOAD_KEYS = (
    "from",
    "to",
    "actor",
    "actor_type",
    "decision",
    "severity",
    "merge_into",
    "agent_run_id",
)
_PLAN_PROPOSED_KEYS = (
    "plan_id",
    "risk",
    "action",
    "target_nodes",
    "requires_approvers",
)
_PLAN_EXECUTED_KEYS = ("plan_id", "outcome")
_NODE_ID = re.compile(LINEAGE_NODE_ID_PATTERN)
_EVIDENCE_KINDS = get_args(EvidenceKind)
_ROOT_CAUSE_CATEGORIES = get_args(RootCauseCategory)

_logger = get_logger(__name__)


def incident_stream_channel(incident_id: UUID | str) -> str:
    """Return the Redis Pub/Sub channel carrying wake-up signals for an incident."""
    return f"datapulse:incidents:{incident_id}:stream"


@dataclass(frozen=True, slots=True)
class StreamCursor:
    """Opaque SSE cursor backed by the committed per-incident publication sequence."""

    seq: int = 0

    def encode(self) -> str:
        return f"{_CURSOR_VERSION}:{self.seq}"

    @classmethod
    def parse(cls, value: str | None) -> "StreamCursor":
        if value is None or not value.strip():
            return cls(0)
        parts = value.strip().split(":")
        if len(parts) != 2 or parts[0] != _CURSOR_VERSION or not parts[1].isdigit():
            raise InvalidInputError("invalid Last-Event-ID cursor")
        seq = int(parts[1])
        if seq <= 0:
            raise InvalidInputError("invalid Last-Event-ID cursor")
        return cls(seq)


@dataclass(frozen=True, slots=True)
class SseEvent:
    """One Server-Sent Event ready to serialize onto the HTTP stream."""

    id: str
    event: SseEventType
    incident_id: UUID
    ts: datetime
    payload: dict[str, Any]

    def format_sse(self) -> str:
        """Render the event in the standard `text/event-stream` wire format."""
        timestamp = self.ts if self.ts.tzinfo is not None else self.ts.replace(tzinfo=UTC)
        envelope = {
            "incident_id": str(self.incident_id),
            "ts": timestamp.astimezone(UTC).isoformat(),
            "payload": self.payload,
        }
        data = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
        return f"id: {self.id}\nevent: {self.event}\ndata: {data}\n\n"


def publish_incident_stream_events(session: Session, incident_id: UUID) -> int:
    """Serialize publication of newly committed events for `incident_id`.

    Acquires a per-incident transaction advisory lock, discovers all committed
    `incident_events` and `agent_steps` rows not yet recorded in
    `incident_stream_events`, and appends them with strictly increasing `seq`.
    Because rows become visible only after their originating transaction commits,
    a late-committing transaction with an earlier UUID is still discovered and
    assigned the next `seq` rather than being skipped.
    """
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": f"incident_stream:{incident_id}"},
    )

    ie_published = exists(
        select(1).where(
            IncidentStreamEvent.source == "incident_event",
            IncidentStreamEvent.source_id == IncidentEvent.id,
        )
    )
    ie_stmt = (
        select(IncidentEvent)
        .where(
            IncidentEvent.incident_id == incident_id,
            IncidentEvent.event_type.in_(INCIDENT_EVENT_SSE_TYPES),
            ~ie_published,
        )
        .order_by(IncidentEvent.id.asc())
    )

    step_published = exists(
        select(1).where(
            IncidentStreamEvent.source == "agent_step",
            IncidentStreamEvent.source_id == AgentStep.id,
        )
    )
    step_stmt = (
        select(AgentStep, AgentRun.agent)
        .join(AgentRun, AgentStep.agent_run_id == AgentRun.id)
        .where(AgentRun.incident_id == incident_id, ~step_published)
        .order_by(AgentStep.id.asc())
    )

    pending: list[
        tuple[
            UUID,
            int,
            Literal["incident_event", "agent_step"],
            SseEventType,
            datetime,
            dict[str, Any],
        ]
    ] = []
    for row in session.scalars(ie_stmt):
        event_type = cast(SseEventType, row.event_type)
        pending.append(
            (
                row.id,
                0,
                "incident_event",
                event_type,
                row.created_at,
                _incident_event_payload(row, event_type),
            )
        )
    for step, agent_name in session.execute(step_stmt).all():
        pending.append(
            (
                step.id,
                1,
                "agent_step",
                "agent.step",
                step.created_at,
                _agent_step_payload(step, agent_name),
            )
        )

    if not pending:
        return 0

    pending.sort(key=lambda item: (item[0], item[1]))
    current_max = session.scalar(
        select(func.coalesce(func.max(IncidentStreamEvent.seq), 0)).where(
            IncidentStreamEvent.incident_id == incident_id
        )
    )
    next_seq = int(current_max or 0)

    for source_id, _, source, event_type, ts, payload in pending:
        next_seq += 1
        session.add(
            IncidentStreamEvent(
                incident_id=incident_id,
                seq=next_seq,
                source=source,
                source_id=source_id,
                event_type=event_type,
                ts=ts,
                payload=payload,
            )
        )
    session.flush()
    return len(pending)


def fetch_incident_stream_events(
    session: Session,
    incident_id: UUID,
    cursor: StreamCursor,
    *,
    limit: int = 200,
) -> tuple[list[SseEvent], StreamCursor]:
    """Publish any newly committed rows and return events strictly after `cursor`."""
    publish_incident_stream_events(session, incident_id)

    rows = list(
        session.scalars(
            select(IncidentStreamEvent)
            .where(
                IncidentStreamEvent.incident_id == incident_id,
                IncidentStreamEvent.seq > cursor.seq,
            )
            .order_by(IncidentStreamEvent.seq.asc())
            .limit(limit)
        )
    )
    events: list[SseEvent] = []
    next_cursor = cursor
    for row in rows:
        next_cursor = StreamCursor(row.seq)
        event_type = cast(SseEventType, row.event_type)
        events.append(
            SseEvent(
                id=next_cursor.encode(),
                event=event_type,
                incident_id=incident_id,
                ts=row.ts,
                payload=(
                    row.payload
                    if event_type == "agent.step"
                    else _public_incident_payload(event_type, row.payload)
                ),
            )
        )
    return events, next_cursor


def _incident_event_payload(row: IncidentEvent, event_type: SseEventType) -> dict[str, Any]:
    raw: dict[str, Any] = row.payload or {}
    if event_type == "incident.status_changed":
        raw = {
            **raw,
            "from": row.from_status,
            "to": row.to_status,
            "actor": row.actor,
            "actor_type": row.actor_type,
        }
    return _public_incident_payload(event_type, raw)


def _public_incident_payload(event_type: SseEventType, raw: dict[str, Any]) -> dict[str, Any]:
    """Use the same public projection for new events and previously stored journal entries."""
    if event_type == "agent.hypothesis":
        return _public_hypothesis(raw)
    keys = {
        "incident.status_changed": _STATUS_PAYLOAD_KEYS,
        "plan.proposed": _PLAN_PROPOSED_KEYS,
        "plan.executed": _PLAN_EXECUTED_KEYS,
    }.get(event_type, ())
    return {key: raw[key] for key in keys if key in raw}


def _public_hypothesis(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep RCA classifications and evidence metadata without SQL or model-written prose."""
    result: dict[str, Any] = {}
    root = raw.get("root_node")
    if isinstance(root, str) and _NODE_ID.fullmatch(root):
        result["root_node"] = root
    category = raw.get("category")
    if category in _ROOT_CAUSE_CATEGORIES:
        result["category"] = category
    confidence = raw.get("confidence")
    if isinstance(confidence, (int, float)) and 0 <= confidence <= 1:
        result["confidence"] = confidence
    alternatives = raw.get("alternatives")
    if isinstance(alternatives, list):
        result["alternatives"] = [
            item
            for item in cast(list[object], alternatives)
            if isinstance(item, str) and _NODE_ID.fullmatch(item)
        ]
    evidence = raw.get("evidence")
    if isinstance(evidence, list):
        items: list[dict[str, Any]] = []
        for item in cast(list[object], evidence):
            if not isinstance(item, dict):
                continue
            entry = cast(dict[str, object], item)
            kind, valid = entry.get("kind"), entry.get("valid")
            if kind in _EVIDENCE_KINDS:
                items.append({"kind": kind, "valid": valid if isinstance(valid, bool) else None})
        result["evidence"] = items
    return result


def _agent_step_payload(step: AgentStep, agent_name: str) -> dict[str, Any]:
    """Project only explicitly allowlisted operational and masked fields of `AgentStep`.

    Excludes prompts, raw tool arguments (including SQL text), and free-form model text.
    """
    payload: dict[str, Any] = {
        "step_id": str(step.id),
        "agent_run_id": str(step.agent_run_id),
        "agent": agent_name,
        "position": step.position,
        "step_type": step.step_type,
        "name": step.name,
        "input_tokens": step.input_tokens,
        "output_tokens": step.output_tokens,
        "cost_usd": float(step.cost_usd),
        "latency_ms": step.latency_ms,
        "is_verified": step.is_verified,
    }
    output: dict[str, Any] = step.output or {}

    if step.step_type == "reason":
        tool_calls = output.get("tool_calls")
        if isinstance(tool_calls, list):
            names: list[str] = []
            for tc in cast(list[object], tool_calls):
                if isinstance(tc, dict):
                    name = cast(dict[str, Any], tc).get("name")
                    if isinstance(name, str):
                        names.append(name)
            payload["tool_calls"] = names
    elif step.step_type == "tool":
        if "result" in output:
            # Tool outputs are already PII-masked by AgentTools before persistence.
            payload["result"] = output["result"]
    elif step.step_type == "hypothesis":
        for key in ("accepted", "valid_evidence_count", "invalid_evidence_count", "reason"):
            if key in output:
                payload[key] = output[key]
    elif step.step_type == "error" and "code" in output:
        payload["code"] = output["code"]

    return {key: value for key, value in payload.items() if key in SAFE_AGENT_STEP_FIELDS}


class SseNotifier:
    """Publish lightweight Redis Pub/Sub wake-up signals for incident SSE streams."""

    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url

    def notify(self, event: DomainEvent) -> None:
        """Wake up subscribers when a stream-relevant domain event is dispatched."""
        if event.name not in SSE_EVENT_TYPES:
            return
        incident_id = event.payload.get("incident_id")
        if not isinstance(incident_id, str) or not incident_id:
            return
        self.publish_wakeup(incident_id, event_name=event.name)

    def publish_wakeup(self, incident_id: UUID | str, *, event_name: str = "agent.step") -> None:
        """Signal active SSE streams for `incident_id` to read newly committed rows."""
        channel = incident_stream_channel(incident_id)
        message = json.dumps(
            {"incident_id": str(incident_id), "event": event_name},
            separators=(",", ":"),
        )
        try:
            with self._client() as client:
                client.publish(channel, message)  # pyright: ignore[reportUnknownMemberType]
        except RedisError as exc:
            _logger.warning(
                "sse_wakeup_publish_failed",
                incident_id=str(incident_id),
                event_name=event_name,
                error=type(exc).__name__,
            )

    def _client(self) -> Redis:
        return Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            self._redis_url,
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=1,
            retry=Retry(NoBackoff(), 0),
        )
