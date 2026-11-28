"""Tests for the in-process test doubles."""

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from datapulse_core.errors import NotFoundError
from datapulse_core.models import DomainEvent
from datapulse_core.testing import InlineTaskQueue, InMemoryNotifier


@pytest.mark.unit
def test_in_memory_notifier_records_events_in_order() -> None:
    notifier = InMemoryNotifier()
    first = DomainEvent(name="incident.opened", payload={"incident_id": "a"})
    second = DomainEvent(name="plan.proposed", payload={"plan_id": "p"})

    notifier.notify(first)
    notifier.notify(second)

    assert notifier.events == [first, second]
    assert notifier.of_type("plan.proposed") == [second]
    notifier.clear()
    assert notifier.events == []


@pytest.mark.unit
def test_inline_queue_runs_sync_and_async_handlers_immediately() -> None:
    queue = InlineTaskQueue()
    seen: list[tuple[str, Mapping[str, Any]]] = []

    def sync_handler(payload: Mapping[str, Any]) -> None:
        seen.append(("sync", payload))

    async def async_handler(payload: Mapping[str, Any]) -> None:
        await asyncio.sleep(0)
        seen.append(("async", payload))

    queue.register("investigate", sync_handler)
    queue.register("execute", async_handler)

    async def scenario() -> tuple[str, str]:
        first = await queue.enqueue("investigate", {"incident_id": "a"})
        second = await queue.enqueue("execute", {"plan_id": "p"})
        return first, second

    first_id, second_id = asyncio.run(scenario())

    assert seen == [("sync", {"incident_id": "a"}), ("async", {"plan_id": "p"})]
    assert first_id != second_id
    assert [task.name for task in queue.enqueued] == ["investigate", "execute"]
    assert queue.enqueued[0].task_id == first_id


@pytest.mark.unit
def test_inline_queue_records_tasks_without_handlers_when_allowed() -> None:
    queue = InlineTaskQueue(require_handlers=False)

    task_id = asyncio.run(queue.enqueue("unknown", {}))

    assert queue.enqueued[0].task_id == task_id


@pytest.mark.unit
def test_inline_queue_rejects_unknown_tasks_by_default() -> None:
    queue = InlineTaskQueue()

    with pytest.raises(NotFoundError, match="unknown"):
        asyncio.run(queue.enqueue("unknown", {}))


@pytest.mark.unit
def test_inline_queue_copies_payloads() -> None:
    queue = InlineTaskQueue(require_handlers=False)
    payload = {"key": "value"}

    asyncio.run(queue.enqueue("task", payload))
    payload["key"] = "changed"

    assert queue.enqueued[0].payload == {"key": "value"}
