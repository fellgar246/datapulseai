"""Unit tests for SSE cursor encoding, wire formatting, safe payload projection, and SseNotifier."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from datapulse_core.db.tables import AgentStep, IncidentEvent
from datapulse_core.errors import InvalidInputError
from datapulse_core.events import (
    anomaly_detected_event,
    incident_status_changed_event,
    plan_proposed_event,
)
from datapulse_core.ids import new_id
from datapulse_core.notifiers.sse import (
    SAFE_AGENT_STEP_FIELDS,
    SseEvent,
    SseNotifier,
    StreamCursor,
    _agent_step_payload,
    _incident_event_payload,
    incident_stream_channel,
)

pytestmark = pytest.mark.unit


def test_stream_cursor_roundtrip_and_validation() -> None:
    empty = StreamCursor.parse(None)
    assert empty == StreamCursor(0)
    assert StreamCursor.parse("   ") == StreamCursor(0)

    cursor = StreamCursor(42)
    encoded = cursor.encode()
    assert StreamCursor.parse(encoded) == cursor

    for bad in ("v1:-:-", "v2:0", "v2:-1", "v2:abc", "not-a-cursor", "v3:1"):
        with pytest.raises(InvalidInputError):
            StreamCursor.parse(bad)


def test_sse_event_format_wire_envelope() -> None:
    inc_id = new_id()
    ts = datetime(2026, 12, 11, 16, 0, 0, tzinfo=UTC)
    event = SseEvent(
        id=StreamCursor(1).encode(),
        event="incident.status_changed",
        incident_id=inc_id,
        ts=ts,
        payload={"from": "open", "to": "triaging", "actor": "triage"},
    )
    rendered = event.format_sse()
    lines = rendered.splitlines()
    assert lines[0] == f"id: {event.id}"
    assert lines[1] == "event: incident.status_changed"
    assert lines[2].startswith("data: ")
    assert rendered.endswith("\n\n")
    body = json.loads(lines[2].removeprefix("data: "))
    assert body == {
        "incident_id": str(inc_id),
        "ts": "2026-12-11T16:00:00+00:00",
        "payload": {"from": "open", "to": "triaging", "actor": "triage"},
    }


def test_agent_step_payload_excludes_sensitive_prompt_args_and_model_text() -> None:
    sensitive = "synthetic-pii-secret-98765"
    reason_step = AgentStep(
        id=new_id(),
        agent_run_id=new_id(),
        position=1,
        step_type="reason",
        name=None,
        input={
            "system": f"SYSTEM PROMPT {sensitive}",
            "messages": [{"role": "user", "content": f"Inspect {sensitive}"}],
        },
        output={
            "content": f"Free-form model text mentioning {sensitive}",
            "tool_calls": [
                {
                    "id": "tc1",
                    "name": "run_sql_readonly",
                    "arguments": {
                        "query": f"SELECT * FROM raw.customers WHERE email='{sensitive}'"
                    },
                }
            ],
        },
        input_tokens=100,
        output_tokens=20,
        cost_usd=Decimal("0.001"),
        latency_ms=42,
    )
    projected_reason = _agent_step_payload(reason_step, "rca")
    assert set(projected_reason) <= SAFE_AGENT_STEP_FIELDS
    assert sensitive not in json.dumps(projected_reason)
    assert "summary" not in projected_reason
    assert "content" not in projected_reason
    assert "input" not in projected_reason
    assert projected_reason["tool_calls"] == ["run_sql_readonly"]
    assert projected_reason["input_tokens"] == 100
    assert projected_reason["latency_ms"] == 42

    tool_step = AgentStep(
        id=new_id(),
        agent_run_id=new_id(),
        position=2,
        step_type="tool",
        name="run_sql_readonly",
        input={
            "id": "tc2",
            "name": "run_sql_readonly",
            "arguments": {"query": f"SELECT email FROM raw.customers WHERE email = '{sensitive}'"},
        },
        output={
            "result": {
                "columns": ["email"],
                "rows": [["***MASKED***"]],
                "truncated": False,
                "elapsed_ms": 1.2,
            }
        },
        input_tokens=0,
        output_tokens=0,
        cost_usd=Decimal(0),
        latency_ms=5,
    )
    projected_tool = _agent_step_payload(tool_step, "rca")
    assert set(projected_tool) <= SAFE_AGENT_STEP_FIELDS
    assert sensitive not in json.dumps(projected_tool)
    assert "arguments" not in projected_tool
    assert projected_tool["name"] == "run_sql_readonly"
    assert projected_tool["result"]["rows"] == [["***MASKED***"]]


def test_incident_event_payload_whitelists_fields() -> None:
    row = IncidentEvent(
        id=new_id(),
        incident_id=new_id(),
        actor_type="agent",
        actor="triage",
        event_type="incident.status_changed",
        from_status="triaging",
        to_status="investigating",
        payload={"decision": "investigate", "severity": "high", "internal_secret": "drop-me"},
    )
    projected = _incident_event_payload(row, "incident.status_changed")
    assert projected == {
        "from": "triaging",
        "to": "investigating",
        "actor": "triage",
        "actor_type": "agent",
        "decision": "investigate",
        "severity": "high",
    }
    assert "internal_secret" not in projected


def test_sse_notifier_publishes_only_stream_events_and_swallows_redis_errors() -> None:
    notifier = SseNotifier("redis://127.0.0.1:6379/0")
    inc_id = new_id()
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client

    with patch.object(notifier, "_client", return_value=fake_client):
        notifier.notify(
            anomaly_detected_event(
                anomaly_id=new_id(), dataset="raw.orders", kind="volume", score=4.2
            )
        )
        assert fake_client.publish.call_count == 0

        notifier.notify(
            incident_status_changed_event(
                incident_id=inc_id, previous="open", target="triaging", actor="triage"
            )
        )
        notifier.notify(plan_proposed_event(plan_id=new_id(), incident_id=inc_id, risk="low"))

    assert fake_client.publish.call_count == 2
    channel = incident_stream_channel(inc_id)
    assert fake_client.publish.call_args_list[0].args[0] == channel
    assert fake_client.publish.call_args_list[1].args[0] == channel

    broken = MagicMock()
    broken.__enter__.return_value = broken
    broken.publish.side_effect = RedisConnectionError("redis down")
    with patch.object(notifier, "_client", return_value=broken):
        notifier.publish_wakeup(inc_id, event_name="agent.step")
