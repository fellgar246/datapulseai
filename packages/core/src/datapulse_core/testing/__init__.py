"""In-process test doubles for the core interfaces.

Use them in tests and local tools only; production code must receive real
adapters through dependency injection.
"""

import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from datapulse_core.errors import NotFoundError
from datapulse_core.ids import new_id
from datapulse_core.models import DomainEvent, EventName

__all__ = ["EnqueuedTask", "InMemoryNotifier", "InlineTaskQueue", "TaskHandler"]

TaskHandler = Callable[[Mapping[str, Any]], Awaitable[object] | object]


@dataclass
class InMemoryNotifier:
    """A `Notifier` that keeps every event it receives, in order."""

    events: list[DomainEvent] = field(default_factory=list[DomainEvent])

    def notify(self, event: DomainEvent) -> None:
        self.events.append(event)

    def of_type(self, name: EventName) -> list[DomainEvent]:
        """Return the received events with the given name."""
        return [event for event in self.events if event.name == name]

    def clear(self) -> None:
        self.events.clear()


@dataclass(frozen=True)
class EnqueuedTask:
    """A task accepted by `InlineTaskQueue`."""

    task_id: str
    name: str
    payload: Mapping[str, Any]


class InlineTaskQueue:
    """A `TaskQueue` that runs each task immediately, in the caller's event loop.

    Args:
        require_handlers: When true (the default), enqueueing a task without a
            registered handler raises `NotFoundError`; when false, the task is only
            recorded, which is handy to assert what would have been scheduled.
    """

    def __init__(self, *, require_handlers: bool = True) -> None:
        self.require_handlers = require_handlers
        self.enqueued: list[EnqueuedTask] = []
        self._handlers: dict[str, TaskHandler] = {}

    def register(self, task_name: str, handler: TaskHandler) -> None:
        """Run `handler(payload)` whenever `task_name` is enqueued."""
        self._handlers[task_name] = handler

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        handler = self._handlers.get(task_name)
        if handler is None and self.require_handlers:
            raise NotFoundError(
                f"no handler registered for task {task_name!r}", context={"task": task_name}
            )
        task = EnqueuedTask(task_id=str(new_id()), name=task_name, payload=dict(payload))
        self.enqueued.append(task)
        if handler is not None:
            outcome = handler(task.payload)
            if inspect.isawaitable(outcome):
                await outcome
        return task.task_id
