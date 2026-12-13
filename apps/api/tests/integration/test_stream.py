"""Integration tests for GET /api/v1/incidents/{id}/stream with PostgreSQL and Redis."""

import asyncio
import json
import os
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from datapulse_agents.runtime.budget import BudgetLimits
from datapulse_agents.runtime.recorder import AgentRecorder
from datapulse_api.auth import create_access_token
from datapulse_api.main import create_app
from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import AgentStep, Incident, IncidentEvent, IncidentStreamEvent
from datapulse_core.ids import new_id
from datapulse_core.incidents.service import IncidentService
from datapulse_core.notifiers.sse import SAFE_AGENT_STEP_FIELDS, SseNotifier
from datapulse_core.settings import Settings
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class ParsedSse:
    id: str
    event: str
    data: dict[str, Any]


async def _iter_sse(response: httpx.Response) -> AsyncIterator[ParsedSse]:
    event_id: str | None = None
    event_name: str | None = None
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if event_id is not None and event_name is not None and data_lines:
                yield ParsedSse(
                    id=event_id,
                    event=event_name,
                    data=json.loads("\n".join(data_lines)),
                )
            event_id = None
            event_name = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("id: "):
            event_id = line[4:]
        elif line.startswith("event: "):
            event_name = line[7:]
        elif line.startswith("data: "):
            data_lines.append(line[6:])


async def _next_event(stream: AsyncIterator[ParsedSse], *, timeout_s: float = 5.0) -> ParsedSse:
    return await asyncio.wait_for(anext(stream), timeout=timeout_s)


def _redis_url() -> str:
    return os.environ.get("DATAPULSE_TEST_REDIS_URL", "redis://127.0.0.1:1/0")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _run_uvicorn(app: FastAPI) -> Iterator[str]:
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("test uvicorn server failed to start")
        time.sleep(0.05)
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def _settings_for(migrated: Database) -> Settings:
    return Settings.model_validate(
        {
            "env": "ci",
            "db_url": migrated.url_for("datapulse_api"),
            "db_agent_url": migrated.url_for("datapulse_agent"),
            "db_executor_url": migrated.url_for("datapulse_executor"),
            "db_pipeline_url": migrated.url_for("datapulse_pipeline"),
            "redis_url": _redis_url(),
            "jwt_secret": "test-secret",
        }
    )


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def stream_url(migrated: Database) -> Iterator[str]:
    app: FastAPI = create_app(_settings_for(migrated), health_checks=[])
    app.state.sse_poll_interval_s = 0.05
    app.state.sse_keepalive_interval_s = 5.0
    with _run_uvicorn(app) as url:
        yield url


def _viewer_headers() -> dict[str, str]:
    token = create_access_token(
        user_id=new_id(),
        email="viewer@datapulse.local",
        display_name="Test Viewer",
        role="viewer",
        secret="test-secret",
    )
    return {"Authorization": f"Bearer {token}"}


def _create_incident(engine: Engine, *, title: str = "Orders incident") -> UUID:
    with Session(engine) as session, session.begin():
        incident = Incident(
            title=title,
            status="open",
            severity="high",
            candidate_root_node="raw.orders",
            detected_at=datetime.now(UTC),
        )
        session.add(incident)
        session.flush()
        return incident.id


def test_stream_returns_404_for_missing_incident_and_422_for_bad_cursor(
    api_engine: Engine, stream_url: str
) -> None:
    inc_id = _create_incident(api_engine)

    async def _run() -> None:
        async with httpx.AsyncClient(base_url=stream_url, headers=_viewer_headers()) as client:
            missing = await client.get(f"/api/v1/incidents/{new_id()}/stream")
            assert missing.status_code == 404
            assert missing.json()["code"] == "not_found"

            bad_cursor = await client.get(
                f"/api/v1/incidents/{inc_id}/stream",
                headers={"Last-Event-ID": "malformed-cursor"},
            )
            assert bad_cursor.status_code == 422
            assert bad_cursor.json()["code"] == "invalid_input"

    asyncio.run(_run())


@pytest.mark.parametrize("already_published", [False, True])
def test_stream_projects_safe_hypothesis_fields_on_publish_and_replay(
    api_engine: Engine, stream_url: str, already_published: bool
) -> None:
    incident_id = _create_incident(api_engine)
    sensitive = "synthetic-pii@example.test"
    hypothesis = {
        "root_node": "source.orders",
        "category": "schema_change",
        "confidence": 0.9,
        "alternatives": ["raw.orders", sensitive],
        "explanation": f"Examined {sensitive}",
        "evidence": [
            {
                "kind": "query",
                "valid": True,
                "summary": sensitive,
                "query": f"SELECT '{sensitive}'",
            },
            {"kind": "knowledge", "valid": False, "citation": {"title": sensitive}},
        ],
    }
    with Session(api_engine) as session, session.begin():
        event = IncidentEvent(
            incident_id=incident_id,
            actor_type="agent",
            actor="rca",
            event_type="agent.hypothesis",
            payload=hypothesis,
        )
        session.add(event)
        if already_published:
            session.flush()
            session.add(
                IncidentStreamEvent(
                    incident_id=incident_id,
                    seq=1,
                    source="incident_event",
                    source_id=event.id,
                    event_type=event.event_type,
                    ts=event.created_at,
                    payload=hypothesis,
                )
            )

    async def _run() -> None:
        async with (
            httpx.AsyncClient(base_url=stream_url, headers=_viewer_headers()) as client,
            client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as response,
        ):
            assert response.status_code == 200
            streamed = await _next_event(_iter_sse(response))
            assert streamed.id == "v2:1"
            assert streamed.event == "agent.hypothesis"
            assert sensitive not in json.dumps(streamed.data)
            assert streamed.data["payload"] == {
                "root_node": "source.orders",
                "category": "schema_change",
                "confidence": 0.9,
                "alternatives": ["raw.orders"],
                "evidence": [
                    {"kind": "query", "valid": True},
                    {"kind": "knowledge", "valid": False},
                ],
            }

    asyncio.run(_run())
    if not already_published:
        with Session(api_engine) as session:
            stored = session.scalars(
                select(IncidentStreamEvent).where(IncidentStreamEvent.incident_id == incident_id)
            ).one()
            assert sensitive not in json.dumps(stored.payload)


def test_stream_delivers_live_steps_before_completion_in_order_and_isolates_incidents(
    api_engine: Engine, stream_url: str
) -> None:
    incident_a = _create_incident(api_engine, title="Incident A")
    incident_b = _create_incident(api_engine, title="Incident B")
    sessions = create_session_factory(api_engine)
    notifier = SseNotifier(_redis_url())
    recorder = AgentRecorder(
        sessions,
        BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal("1.0")),
        on_commit=lambda inc_id, event_name: notifier.publish_wakeup(inc_id, event_name=event_name),
    )

    svc = IncidentService()
    with Session(api_engine) as session, session.begin():
        svc.transition(session, incident_a, "triaging", actor_type="system", actor="triage")
        svc.transition(
            session,
            incident_a,
            "investigating",
            actor_type="agent",
            actor="triage",
            payload={"decision": "investigate", "severity": "high"},
        )
        svc.transition(session, incident_b, "triaging", actor_type="system", actor="triage")

    run_a = recorder.start("rca", "test-model", incident_id=incident_a)
    run_b = recorder.start("rca", "test-model", incident_id=incident_b)

    async def _run() -> None:
        async with (
            httpx.AsyncClient(base_url=stream_url, headers=_viewer_headers()) as client,
            client.stream("GET", f"/api/v1/incidents/{incident_a}/stream") as response,
        ):
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            events = _iter_sse(response)

            ev1 = await _next_event(events)
            ev2 = await _next_event(events)
            assert ev1.event == "incident.status_changed"
            assert ev1.data["payload"]["to"] == "triaging"
            assert ev2.event == "incident.status_changed"
            assert ev2.data["payload"]["to"] == "investigating"
            assert ev1.data["incident_id"] == str(incident_a)
            assert ev2.data["incident_id"] == str(incident_a)

            with recorder.step(run_b, "tool", {"arguments": {"query": "SELECT 1"}}, name="sql"):
                pass

            with recorder.step(
                run_a,
                "tool",
                {"id": "tc1", "name": "run_sql_readonly", "arguments": {"query": "SELECT 1"}},
                name="run_sql_readonly",
            ) as recorded:
                recorded.output = {
                    "result": {
                        "columns": ["email"],
                        "rows": [["***MASKED***"]],
                        "truncated": False,
                        "elapsed_ms": 1.0,
                    }
                }

            ev3 = await _next_event(events)
            assert ev3.event == "agent.step"
            assert ev3.data["incident_id"] == str(incident_a)
            assert ev3.data["payload"]["position"] == 1
            assert ev3.data["payload"]["name"] == "run_sql_readonly"
            assert ev3.data["payload"]["result"]["rows"] == [["***MASKED***"]]

            with Session(api_engine) as session, session.begin():
                session.add(
                    IncidentEvent(
                        incident_id=incident_a,
                        actor_type="agent",
                        actor="rca",
                        event_type="agent.hypothesis",
                        payload={
                            "root_node": "source.orders",
                            "category": "schema_change",
                            "explanation": "Renamed amount to amount_cents.",
                            "evidence": [],
                            "confidence": 0.9,
                        },
                    )
                )
                session.add(
                    IncidentEvent(
                        incident_id=incident_a,
                        actor_type="agent",
                        actor="remediation",
                        event_type="plan.proposed",
                        payload={"plan_id": str(new_id()), "risk": "low"},
                    )
                )
                session.add(
                    IncidentEvent(
                        incident_id=incident_a,
                        actor_type="system",
                        actor="executor",
                        event_type="plan.executed",
                        payload={"plan_id": str(new_id()), "outcome": "promoted"},
                    )
                )
            notifier.publish_wakeup(incident_a, event_name="plan.executed")

            ev4 = await _next_event(events)
            ev5 = await _next_event(events)
            ev6 = await _next_event(events)
            assert [ev4.event, ev5.event, ev6.event] == [
                "agent.hypothesis",
                "plan.proposed",
                "plan.executed",
            ]
            assert ev4.data["payload"]["root_node"] == "source.orders"
            assert ev5.data["payload"]["risk"] == "low"
            assert ev6.data["payload"]["outcome"] == "promoted"

    asyncio.run(_run())


def test_stream_disconnect_and_reconnect_with_last_event_id_preserves_order_without_gaps(
    api_engine: Engine, stream_url: str
) -> None:
    incident_id = _create_incident(api_engine, title="Reconnect test")
    sessions = create_session_factory(api_engine)
    notifier = SseNotifier(_redis_url())
    recorder = AgentRecorder(
        sessions,
        BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal("1.0")),
        on_commit=lambda inc_id, event_name: notifier.publish_wakeup(inc_id, event_name=event_name),
    )

    svc = IncidentService()
    with Session(api_engine) as session, session.begin():
        svc.transition(session, incident_id, "triaging", actor_type="system", actor="triage")
        svc.transition(session, incident_id, "investigating", actor_type="agent", actor="triage")

    run_id = recorder.start("rca", "test-model", incident_id=incident_id)
    with recorder.step(run_id, "reason", {"system": "hidden"}) as rec:
        rec.output = {"content": "Step 1 reasoning", "tool_calls": []}

    async def _run() -> None:
        async with httpx.AsyncClient(base_url=stream_url, headers=_viewer_headers()) as client:
            seen_first: list[ParsedSse] = []
            async with client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as resp1:
                assert resp1.status_code == 200
                iter1 = _iter_sse(resp1)
                seen_first.append(await _next_event(iter1))
                seen_first.append(await _next_event(iter1))

            last_event_id = seen_first[-1].id

            with recorder.step(run_id, "reason", {"system": "hidden"}) as rec2:
                rec2.output = {"content": "Step 2 while disconnected", "tool_calls": []}

            seen_second: list[ParsedSse] = []
            async with client.stream(
                "GET",
                f"/api/v1/incidents/{incident_id}/stream",
                headers={"Last-Event-ID": last_event_id},
            ) as resp2:
                assert resp2.status_code == 200
                iter2 = _iter_sse(resp2)
                seen_second.append(await _next_event(iter2))
                seen_second.append(await _next_event(iter2))

                with Session(api_engine) as session, session.begin():
                    session.add(
                        IncidentEvent(
                            incident_id=incident_id,
                            actor_type="agent",
                            actor="rca",
                            event_type="agent.hypothesis",
                            payload={
                                "root_node": "source.orders",
                                "category": "schema_change",
                                "explanation": "Live hypothesis after reconnect.",
                                "evidence": [],
                                "confidence": 0.91,
                            },
                        )
                    )
                notifier.publish_wakeup(incident_id, event_name="agent.hypothesis")
                seen_second.append(await _next_event(iter2))

            all_events = [*seen_first, *seen_second]
            assert [e.event for e in all_events] == [
                "incident.status_changed",
                "incident.status_changed",
                "agent.step",
                "agent.step",
                "agent.hypothesis",
            ]
            assert len({e.id for e in all_events}) == len(all_events)
            assert seen_second[0].data["payload"]["position"] == 1
            assert seen_second[1].data["payload"]["position"] == 2
            assert seen_second[2].data["payload"]["root_node"] == "source.orders"
            assert "hidden" not in json.dumps(seen_second[0].data)

    with suppress(KeyboardInterrupt):
        asyncio.run(_run())


def test_stream_delivers_out_of_order_committed_step_on_reconnect_without_duplicates(
    api_engine: Engine, stream_url: str
) -> None:
    """Regression 1: a smaller-UUID step committing after a larger-UUID step is not skipped."""
    incident_id = _create_incident(api_engine, title="Out-of-order commits")
    sessions = create_session_factory(api_engine)
    recorder = AgentRecorder(
        sessions, BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal("1.0"))
    )
    run_early = recorder.start("rca", "test-model", incident_id=incident_id)
    run_late = recorder.start("rca", "test-model", incident_id=incident_id)

    early_step_id = new_id()
    later_step_id = new_id()
    assert early_step_id < later_step_id

    tx1 = Session(api_engine)
    try:
        # Tx1 inserts the smaller-UUID step and stays open (uncommitted).
        tx1.add(
            AgentStep(
                id=early_step_id,
                agent_run_id=run_early,
                position=1,
                step_type="tool",
                name="get_lineage",
                input={},
                output={"result": {"nodes": ["source.orders"]}},
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(0),
                latency_ms=3,
            )
        )
        tx1.flush()

        # Tx2 inserts the larger-UUID step and commits immediately.
        with Session(api_engine) as tx2, tx2.begin():
            tx2.add(
                AgentStep(
                    id=later_step_id,
                    agent_run_id=run_late,
                    position=1,
                    step_type="tool",
                    name="run_sql_readonly",
                    input={},
                    output={"result": {"rows": [[1]]}},
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=Decimal(0),
                    latency_ms=4,
                )
            )

        async def _run() -> None:
            async with httpx.AsyncClient(base_url=stream_url, headers=_viewer_headers()) as client:
                # Client receives the committed larger-UUID step and disconnects.
                async with client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as resp1:
                    assert resp1.status_code == 200
                    iter1 = _iter_sse(resp1)
                    first = await _next_event(iter1)
                    assert first.event == "agent.step"
                    assert first.data["payload"]["step_id"] == str(later_step_id)

                last_id = first.id

                # Now Tx1 commits the earlier-UUID step.
                tx1.commit()

                # Reconnect with Last-Event-ID: must receive the late-committing step
                # and must NOT duplicate the step already received.
                async with client.stream(
                    "GET",
                    f"/api/v1/incidents/{incident_id}/stream",
                    headers={"Last-Event-ID": last_id},
                ) as resp2:
                    assert resp2.status_code == 200
                    iter2 = _iter_sse(resp2)
                    second = await _next_event(iter2)
                    assert second.event == "agent.step"
                    assert second.data["payload"]["step_id"] == str(early_step_id)
                    assert second.id != first.id

                    with pytest.raises(TimeoutError):
                        await _next_event(iter2, timeout_s=0.3)

        asyncio.run(_run())
    finally:
        tx1.close()


def test_stream_releases_db_connection_on_single_connection_pool(
    migrated: Database,
) -> None:
    """Regression 2: stream must not hold a DB connection from a 1-connection pool while idle."""
    single_engine = create_engine(
        migrated.url_for("datapulse_api"),
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=1.0,
        connect_args={"connect_timeout": 2},
    )
    try:
        incident_id = _create_incident(single_engine, title="Single pool test")
        svc = IncidentService()
        with Session(single_engine) as session, session.begin():
            svc.transition(session, incident_id, "triaging", actor_type="system", actor="triage")

        app: FastAPI = create_app(_settings_for(migrated), health_checks=[])
        app.state.sse_poll_interval_s = 0.2
        app.state.sse_keepalive_interval_s = 5.0

        with _run_uvicorn(app) as base_url:
            # Swap the app's session factory to the 1-connection pool without overflow.
            app.state.engine.dispose()
            app.state.engine = single_engine
            app.state.session_factory = create_session_factory(single_engine)

            async def _run() -> None:
                async with (
                    httpx.AsyncClient(base_url=base_url, headers=_viewer_headers()) as client,
                    client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as resp,
                ):
                    assert resp.status_code == 200
                    events = _iter_sse(resp)
                    first = await _next_event(events)
                    assert first.event == "incident.status_changed"
                    assert first.data["payload"]["to"] == "triaging"

                    # While the SSE stream is open and idle, another query must succeed
                    # on the same 1-connection pool.
                    with single_engine.connect() as conn:
                        assert conn.execute(text("SELECT 1")).scalar_one() == 1

                    detail = await client.get(f"/api/v1/incidents/{incident_id}")
                    assert detail.status_code == 200

            asyncio.run(_run())

            # After disconnect, the pool must have no checked-out connections left.
            deadline = time.monotonic() + 2.0
            pool = single_engine.pool
            assert isinstance(pool, QueuePool)
            while pool.checkedout() != 0 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert pool.checkedout() == 0
            with single_engine.connect() as conn:
                assert conn.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        single_engine.dispose()


def test_stream_excludes_sensitive_prompt_args_and_model_text_while_keeping_masked_result(
    api_engine: Engine, stream_url: str
) -> None:
    """Regression 3: synthetic PII in prompt, args, and model text must never appear in SSE."""
    sensitive = "synthetic-pii-secret-98765"
    incident_id = _create_incident(api_engine, title="PII isolation test")
    sessions = create_session_factory(api_engine)
    recorder = AgentRecorder(
        sessions, BudgetLimits(max_steps=10, max_tokens=50_000, max_cost_usd=Decimal("1.0"))
    )
    run_id = recorder.start("rca", "test-model", incident_id=incident_id)

    with recorder.step(
        run_id,
        "reason",
        {
            "system": f"SYSTEM {sensitive}",
            "messages": [{"role": "user", "content": f"Prompt {sensitive}"}],
        },
    ) as rec1:
        rec1.output = {
            "content": f"Model free text {sensitive}",
            "tool_calls": [
                {
                    "id": "tc1",
                    "name": "run_sql_readonly",
                    "arguments": {
                        "query": f"SELECT * FROM raw.customers WHERE email='{sensitive}'"
                    },
                }
            ],
        }

    with recorder.step(
        run_id,
        "tool",
        {
            "id": "tc1",
            "name": "run_sql_readonly",
            "arguments": {"query": f"SELECT email FROM raw.customers WHERE email='{sensitive}'"},
        },
        name="run_sql_readonly",
    ) as rec2:
        rec2.output = {
            "result": {
                "columns": ["email"],
                "rows": [["***MASKED***"]],
                "truncated": False,
                "elapsed_ms": 1.1,
            }
        }

    async def _run() -> None:
        async with (
            httpx.AsyncClient(base_url=stream_url, headers=_viewer_headers()) as client,
            client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as resp,
        ):
            assert resp.status_code == 200
            events = _iter_sse(resp)
            ev_reason = await _next_event(events)
            ev_tool = await _next_event(events)

            assert ev_reason.event == "agent.step"
            assert ev_tool.event == "agent.step"
            assert set(ev_reason.data["payload"]) <= SAFE_AGENT_STEP_FIELDS
            assert set(ev_tool.data["payload"]) <= SAFE_AGENT_STEP_FIELDS
            assert sensitive not in json.dumps(ev_reason.data)
            assert sensitive not in json.dumps(ev_tool.data)
            assert ev_reason.data["payload"]["tool_calls"] == ["run_sql_readonly"]
            assert ev_tool.data["payload"]["result"]["rows"] == [["***MASKED***"]]

    asyncio.run(_run())
