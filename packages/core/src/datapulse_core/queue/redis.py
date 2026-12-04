"""A TaskQueue backed by a Redis stream."""

import json
from collections.abc import Mapping
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from datapulse_core.errors import DependencyUnavailableError

TASK_STREAM = "datapulse:tasks"


class RedisTaskQueue:
    """Append JSON tasks to Redis, keeping a connection only while enqueueing."""

    def __init__(self, url: str) -> None:
        self._url = url

    async def enqueue(self, task_name: str, payload: Mapping[str, Any]) -> str:
        try:
            client: Redis = Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
                self._url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
                retry=Retry(NoBackoff(), 0),
            )
            async with client:
                return str(
                    await client.xadd(
                        TASK_STREAM, {"task_name": task_name, "payload": json.dumps(dict(payload))}
                    )
                )
        except RedisError as exc:
            raise DependencyUnavailableError(
                "could not enqueue the pipeline event in Redis"
            ) from exc
