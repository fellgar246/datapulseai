"""Redis-backed task queue for background agent investigations."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError, ResponseError

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.ids import new_id

__all__ = [
    "DEFAULT_QUEUE_NAME",
    "EXECUTE_PLAN_TASK",
    "INVESTIGATE_INCIDENT_TASK",
    "PROPOSE_REMEDIATION_TASK",
    "TRIAGE_INCIDENT_TASK",
    "ArqTaskQueue",
    "QueuedTask",
]

DEFAULT_QUEUE_NAME = "datapulse:investigations"
TRIAGE_INCIDENT_TASK = "triage_incident"
INVESTIGATE_INCIDENT_TASK = "investigate_incident"
PROPOSE_REMEDIATION_TASK = "propose_remediation"
EXECUTE_PLAN_TASK = "execute_plan"
_GROUP = "investigation-workers"
_ENQUEUE_ONCE = """
if redis.call('HEXISTS', KEYS[2], ARGV[1]) == 0 then
    redis.call('XADD', KEYS[1], '*', 'job', ARGV[2])
    redis.call('HSET', KEYS[2], ARGV[1], '1')
end
"""
_UPDATE_CLAIM = """
local pending = redis.call('XPENDING', KEYS[1], ARGV[1], ARGV[3], ARGV[3], 1)
if #pending == 0 or pending[1][2] ~= ARGV[2] then return 0 end
if ARGV[4] == 'ack' then
    redis.call('XACK', KEYS[1], ARGV[1], ARGV[3])
    redis.call('XDEL', KEYS[1], ARGV[3])
else
    redis.call('XCLAIM', KEYS[1], ARGV[1], ARGV[2], 0, ARGV[3], 'JUSTID')
end
return 1
"""
type StreamEntries = list[tuple[str, dict[str, str]]]


async def _stream_command(client: Redis, *args: str | int) -> Any:
    return cast(Any, await client.execute_command(*args))  # pyright: ignore[reportUnknownMemberType]


class QueuedTask(BaseModel):
    """A serialized background job stored in the worker queue."""

    model_config = ConfigDict(frozen=True)

    task_id: str
    task_name: str
    payload: dict[str, Any]
    enqueued_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    stream_id: str | None = Field(default=None, exclude=True)


class ArqTaskQueue:
    """Deliver Redis Stream jobs at least once, reclaiming interrupted work."""

    def __init__(
        self, url: str, *, queue_name: str = DEFAULT_QUEUE_NAME, claim_idle_ms: int = 60_000
    ) -> None:
        if claim_idle_ms <= 0:
            raise ValueError("claim_idle_ms must be positive")
        self._url = url
        self._queue_name = queue_name
        self._consumer = str(new_id())
        self._claim_idle_ms = claim_idle_ms
        self._cursor = "0-0"

    @property
    def queue_name(self) -> str:
        return self._queue_name

    @property
    def heartbeat_s(self) -> float:
        return self._claim_idle_ms / 3000

    def _client(self, *, socket_timeout: float = 2.0) -> Redis:
        return Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
            self._url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=socket_timeout,
            retry=Retry(NoBackoff(), 0),
        )

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        """Append a task to the Redis queue and return its generated task ID."""
        task = QueuedTask(task_id=str(new_id()), task_name=task_name, payload=dict(payload))
        try:
            async with self._client() as client:
                await client.xadd(self._queue_name, {"job": task.model_dump_json()})
            return task.task_id
        except RedisError as exc:
            raise DependencyUnavailableError("could not enqueue background task in Redis") from exc

    async def enqueue_once(self, task_name: str, payload: Mapping[str, Any], task_id: str) -> str:
        """Publish a stable job ID once, even if the producer loses its confirmation."""
        task = QueuedTask(task_id=task_id, task_name=task_name, payload=dict(payload))
        try:
            async with self._client() as client:
                await _stream_command(
                    client,
                    "EVAL",
                    _ENQUEUE_ONCE,
                    2,
                    self._queue_name,
                    f"{self._queue_name}:published",
                    task_id,
                    task.model_dump_json(),
                )
        except RedisError as exc:
            raise DependencyUnavailableError("could not enqueue background task in Redis") from exc
        return task_id

    async def dequeue(self, *, timeout_s: int = 1) -> QueuedTask | None:
        """Claim a pending or newly delivered task for this consumer."""
        try:
            async with self._client(socket_timeout=float(timeout_s) + 2.0) as client:
                try:
                    await client.xgroup_create(self._queue_name, _GROUP, id="0-0", mkstream=True)
                except ResponseError as exc:
                    if not str(exc).startswith("BUSYGROUP"):
                        raise
                claimed = cast(
                    "tuple[str, StreamEntries, list[str]]",
                    await _stream_command(
                        client,
                        "XAUTOCLAIM",
                        self._queue_name,
                        _GROUP,
                        self._consumer,
                        self._claim_idle_ms,
                        self._cursor,
                        "COUNT",
                        1,
                    ),
                )
                self._cursor, entries = claimed[:2]
                if not entries:
                    read = cast(
                        "list[tuple[str, StreamEntries]]",
                        await client.xreadgroup(
                            _GROUP,
                            self._consumer,
                            {self._queue_name: ">"},
                            count=1,
                            block=timeout_s * 1000 if timeout_s else None,
                        ),
                    )
                    entries = read[0][1] if read else []
            if not entries:
                return None
            stream_id, fields = entries[0]
            return QueuedTask.model_validate_json(fields["job"]).model_copy(
                update={"stream_id": stream_id}
            )
        except RedisError as exc:
            raise DependencyUnavailableError("could not read background task from Redis") from exc

    async def acknowledge(self, task: QueuedTask) -> bool:
        return await self._update_claim(task, "ack")

    async def renew(self, task: QueuedTask) -> bool:
        return await self._update_claim(task, "renew")

    async def _update_claim(self, task: QueuedTask, action: str) -> bool:
        if task.stream_id is None:
            raise ValueError("task has no stream receipt")
        try:
            async with self._client() as client:
                return bool(
                    await _stream_command(
                        client,
                        "EVAL",
                        _UPDATE_CLAIM,
                        1,
                        self._queue_name,
                        _GROUP,
                        self._consumer,
                        task.stream_id,
                        action,
                    )
                )
        except RedisError as exc:
            raise DependencyUnavailableError("could not update background task in Redis") from exc
