from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy.orm import Session

from datapulse_core.db.session import create_session_factory
from datapulse_core.db.tables import DomainEventRecord
from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.events import (
    EventBus,
    dispatch_pending_events,
    incident_opened_event,
    plan_executed_event,
    stage_event,
)
from datapulse_core.ids import new_id
from datapulse_core.models import DomainEvent
from datapulse_core.notifiers.queue import InvestigationQueueNotifier
from datapulse_core.testing import InMemoryNotifier
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration


def test_open_incident_is_retried_when_queue_is_unavailable(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_pipeline")
    sessions = create_session_factory(engine)
    event = incident_opened_event(
        incident_id=new_id(), severity="high", candidate_root="raw.orders"
    )
    capture = InMemoryNotifier()

    class Queue:
        available = False

        async def enqueue(self, task_name: str, payload: Mapping[str, object]) -> str:
            if not self.available:
                raise DependencyUnavailableError("fixture queue unavailable")
            return "trial-job"

    queue = Queue()
    bus = EventBus([capture], required=[InvestigationQueueNotifier(queue)])
    try:
        with Session(engine) as session, session.begin():
            stage_event(session, event)
        dispatch_pending_events(sessions, bus)
        assert event not in capture.events
        with Session(engine) as session:
            assert session.get_one(DomainEventRecord, event.event_id).dispatched_at is None
        queue.available = True
        dispatch_pending_events(sessions, bus)
        dispatch_pending_events(sessions, bus)
        assert capture.events.count(event) == 1
        with Session(engine) as session:
            assert session.get_one(DomainEventRecord, event.event_id).dispatched_at is not None
    finally:
        engine.dispose()


def test_outbox_preserves_the_envelope_and_only_delivers_committed_events(
    migrated: Database,
) -> None:
    engine = migrated.engine_for("datapulse_pipeline")
    sessions = create_session_factory(engine)
    notifier = InMemoryNotifier()
    bus = EventBus([notifier])
    event = plan_executed_event(plan_id=new_id(), outcome="promoted")
    rollback = plan_executed_event(plan_id=new_id(), outcome="rolled_back")
    key = f"plan.executed:{new_id()}"
    try:
        with Session(engine) as session:
            stage_event(session, rollback)
            dispatch_pending_events(sessions, bus)
            assert rollback not in notifier.events
            session.rollback()
        with Session(engine) as session, session.begin():
            stage_event(session, event, dedupe_key=key)
            stage_event(session, event)
            stage_event(session, rollback, dedupe_key=key)

        dispatch_pending_events(sessions, bus)
        dispatch_pending_events(sessions, bus)
        assert [
            seen for seen in notifier.events if seen.event_id in {event.event_id, rollback.event_id}
        ] == [event]
        with Session(engine) as session:
            assert session.get_one(DomainEventRecord, event.event_id).dispatched_at is not None
            assert session.get(DomainEventRecord, rollback.event_id) is None
    finally:
        engine.dispose()


def test_staging_continues_while_a_notifier_is_waiting(migrated: Database) -> None:
    engine = migrated.engine_for("datapulse_pipeline")
    sessions = create_session_factory(engine)
    first = plan_executed_event(plan_id=new_id(), outcome="promoted")
    second = plan_executed_event(plan_id=new_id(), outcome="rolled_back")
    entered, released = Event(), Event()
    capture = InMemoryNotifier()

    class DelayedNotifier:
        def notify(self, event: DomainEvent) -> None:
            if event.event_id == first.event_id:
                entered.set()
                released.wait(timeout=5)

    bus = EventBus([DelayedNotifier(), capture])
    try:
        with Session(engine) as session, session.begin():
            stage_event(session, first)
        with ThreadPoolExecutor(max_workers=1) as pool:
            dispatch = pool.submit(dispatch_pending_events, sessions, bus)
            try:
                assert entered.wait(timeout=5)
                with Session(engine) as session, session.begin():
                    stage_event(session, second)
                assert not dispatch.done()
            finally:
                released.set()
            dispatch.result(timeout=5)
        assert [
            event for event in capture.events if event.event_id in {first.event_id, second.event_id}
        ] == [first, second]
    finally:
        engine.dispose()
