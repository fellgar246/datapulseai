"""Background worker process consuming incident and remediation tasks from `ArqTaskQueue`."""

import asyncio
from contextlib import suppress
from typing import Any

from datapulse_agents.runtime.budget import BudgetExceededError
from datapulse_core.errors import (
    ConflictError,
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
)
from datapulse_core.logging import configure_logging, get_logger
from datapulse_core.queue.arq import ArqTaskQueue, QueuedTask
from datapulse_core.settings import Settings, get_settings
from datapulse_worker.tasks import dispatch_task

__all__ = ["InvestigationWorker", "main"]

log = get_logger(__name__)


class InvestigationWorker:
    """Poll the task queue and run triage, RCA, remediation and plan execution tasks."""

    def __init__(self, settings: Settings, queue: ArqTaskQueue | None = None) -> None:
        self._settings = settings
        self._queue = queue or ArqTaskQueue(str(settings.redis_url))

    @property
    def queue(self) -> ArqTaskQueue:
        return self._queue

    async def run_once(self, *, timeout_s: int = 1) -> dict[str, Any] | None:
        """Dequeue and process one task, returning its result or `None` on timeout."""
        task = await self._queue.dequeue(timeout_s=timeout_s)
        if task is None:
            return None
        log.info("worker_task_started", task_id=task.task_id, task_name=task.task_name)
        heartbeat = asyncio.create_task(self._renew_claim(task))
        try:
            result = await dispatch_task(
                self._settings, self._queue, task.task_name, task.payload, job_id=task.task_id
            )
            await self._queue.acknowledge(task)
        except (
            BudgetExceededError,
            ConflictError,
            InvalidInputError,
            NotFoundError,
            PermissionDeniedError,
        ):
            await self._queue.acknowledge(task)
            log.warning("worker_task_finished_without_result", task_id=task.task_id)
            return None
        except Exception:
            log.exception(
                "worker_task_pending_retry", task_id=task.task_id, task_name=task.task_name
            )
            raise
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        log.info("worker_task_completed", task_id=task.task_id, task_name=task.task_name)
        return result

    async def _renew_claim(self, task: QueuedTask) -> None:
        while True:
            await asyncio.sleep(self._queue.heartbeat_s)
            try:
                if not await self._queue.renew(task):
                    return
            except DependencyUnavailableError:
                log.warning("worker_task_renewal_failed", task_id=task.task_id)

    async def run_forever(
        self, *, poll_timeout_s: int = 1, stop_event: asyncio.Event | None = None
    ) -> None:
        """Run the polling loop until cancelled or `stop_event` is set."""
        log.info("worker_started", queue=self._queue.queue_name, env=self._settings.env)
        while stop_event is None or not stop_event.is_set():
            try:
                await self.run_once(timeout_s=poll_timeout_s)
            except asyncio.CancelledError:
                break
            except DependencyUnavailableError:
                log.warning("worker_queue_unavailable")
                await asyncio.sleep(poll_timeout_s)
            except Exception:
                # Errors are already logged in `run_once`; continue serving subsequent tasks.
                continue
        log.info("worker_stopped")


def main() -> None:
    """Entry point for `python -m datapulse_worker.main`."""
    configure_logging()
    worker = InvestigationWorker(get_settings())
    with suppress(KeyboardInterrupt):
        asyncio.run(worker.run_forever())


if __name__ == "__main__":
    main()
