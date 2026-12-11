"""Unit tests for ArqTaskQueue and InvestigationQueueNotifier."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.events import anomaly_detected_event, incident_opened_event
from datapulse_core.ids import new_id
from datapulse_core.notifiers.queue import InvestigationQueueNotifier
from datapulse_core.queue.arq import (
    DEFAULT_QUEUE_NAME,
    TRIAGE_INCIDENT_TASK,
    ArqTaskQueue,
)

pytestmark = pytest.mark.unit


def test_arq_queue_enqueue_and_dequeue_roundtrip() -> None:
    fake = AsyncMock()
    fake.__aenter__.return_value = fake
    queue = ArqTaskQueue("redis://127.0.0.1:6379/0")

    async def _run() -> None:
        with patch.object(queue, "_client", return_value=fake):
            task_id = await queue.enqueue(TRIAGE_INCIDENT_TASK, {"incident_id": "inc-1"})
            fields = fake.xadd.call_args.args[1]
            fake.execute_command.side_effect = [("0-0", [], []), 1, ("0-0", [], [])]
            fake.xreadgroup.side_effect = [[(DEFAULT_QUEUE_NAME, [("1-0", fields)])], []]
            task = await queue.dequeue(timeout_s=1)
            assert task is not None
            assert task.stream_id == "1-0"
            assert await queue.acknowledge(task)
            empty = await queue.dequeue(timeout_s=1)

        assert task.task_id == task_id
        assert task.task_name == TRIAGE_INCIDENT_TASK
        assert task.payload == {"incident_id": "inc-1"}
        assert empty is None

    asyncio.run(_run())


def test_arq_queue_wraps_redis_errors() -> None:
    queue = ArqTaskQueue("redis://127.0.0.1:6379/0", queue_name=DEFAULT_QUEUE_NAME)
    broken = AsyncMock()
    broken.__aenter__.return_value = broken
    broken.xadd.side_effect = RedisConnectionError("connection refused")

    async def _run() -> None:
        with (
            patch.object(queue, "_client", return_value=broken),
            pytest.raises(DependencyUnavailableError),
        ):
            await queue.enqueue(TRIAGE_INCIDENT_TASK, {"incident_id": "inc-1"})

    asyncio.run(_run())


def test_investigation_queue_notifier_enqueues_only_incident_opened() -> None:
    enqueued: list[tuple[str, dict[str, Any]]] = []

    class _StubQueue:
        async def enqueue(self, task_name: str, payload: dict[str, Any]) -> str:
            enqueued.append((task_name, dict(payload)))
            return "task-1"

    notifier = InvestigationQueueNotifier(_StubQueue())  # type: ignore[arg-type]
    inc_id = new_id()
    notifier.notify(
        anomaly_detected_event(
            anomaly_id=new_id(), dataset="raw.orders", kind="schema_change", score=1.0
        )
    )
    notifier.notify(
        incident_opened_event(incident_id=inc_id, severity="high", candidate_root="raw.orders")
    )

    assert enqueued == [(TRIAGE_INCIDENT_TASK, {"incident_id": str(inc_id)})]
