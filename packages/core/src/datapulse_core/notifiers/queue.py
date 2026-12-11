"""Notifier that enqueues incident triage when an `incident.opened` event fires."""

import asyncio
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor

from datapulse_core.interfaces import TaskQueue
from datapulse_core.models import DomainEvent
from datapulse_core.queue.arq import TRIAGE_INCIDENT_TASK, ArqTaskQueue

__all__ = ["InvestigationQueueNotifier"]


class InvestigationQueueNotifier:
    """Translate `incident.opened` domain events into queued triage tasks."""

    def __init__(self, queue: TaskQueue) -> None:
        self._queue = queue

    def notify(self, event: DomainEvent) -> None:
        if event.name != "incident.opened":
            return
        incident_id = event.payload.get("incident_id")
        if not isinstance(incident_id, str) or not incident_id:
            return
        payload = {"incident_id": incident_id}
        if isinstance(self._queue, ArqTaskQueue):
            _run_async(self._queue.enqueue_once(TRIAGE_INCIDENT_TASK, payload, str(event.event_id)))
        else:
            _run_async(self._queue.enqueue(TRIAGE_INCIDENT_TASK, payload))


def _run_async[T](coro: Coroutine[object, object, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()
