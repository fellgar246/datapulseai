"""Adapters for the platform task queue."""

from datapulse_core.queue.arq import (
    DEFAULT_QUEUE_NAME,
    EXECUTE_PLAN_TASK,
    INVESTIGATE_INCIDENT_TASK,
    PROPOSE_REMEDIATION_TASK,
    TRIAGE_INCIDENT_TASK,
    ArqTaskQueue,
    QueuedTask,
)
from datapulse_core.queue.redis import TASK_STREAM, RedisTaskQueue

__all__ = [
    "DEFAULT_QUEUE_NAME",
    "EXECUTE_PLAN_TASK",
    "INVESTIGATE_INCIDENT_TASK",
    "PROPOSE_REMEDIATION_TASK",
    "TASK_STREAM",
    "TRIAGE_INCIDENT_TASK",
    "ArqTaskQueue",
    "QueuedTask",
    "RedisTaskQueue",
]
