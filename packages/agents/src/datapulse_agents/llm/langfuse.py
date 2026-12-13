"""Optional Langfuse LLM call & evaluation score recorder (no-op when unconfigured)."""

from datetime import UTC, datetime
from typing import Any

import httpx

from datapulse_core.ids import new_id
from datapulse_core.interfaces import LLMProvider, LLMRequest, LLMResponse
from datapulse_core.logging import get_logger
from datapulse_core.settings import Settings
from datapulse_core.tracing import current_trace_id

__all__ = ["LangfuseClient", "LangfuseProvider", "wrap_with_langfuse"]

_logger = get_logger(__name__)


class LangfuseClient:
    """Minimal Langfuse HTTP ingestion client for generations and evaluation scores."""

    def __init__(
        self,
        *,
        host: str,
        public_key: str,
        secret_key: str,
        timeout_s: float = 3.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = host.rstrip("/") + "/api/public/ingestion"
        self._auth = (public_key, secret_key)
        self._timeout_s = timeout_s
        self._transport = transport

    def record_generation(
        self,
        *,
        trace_id: str,
        model: str,
        prompt_version: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        started_at: datetime,
        ended_at: datetime,
    ) -> None:
        event: dict[str, Any] = {
            "id": str(new_id()),
            "type": "generation-create",
            "timestamp": ended_at.isoformat(),
            "body": {
                "id": str(new_id()),
                "traceId": trace_id,
                "name": "llm.complete",
                "model": model,
                "startTime": started_at.isoformat(),
                "endTime": ended_at.isoformat(),
                "metadata": {"prompt_version": prompt_version},
                "usage": {
                    "input": input_tokens,
                    "output": output_tokens,
                    "total": input_tokens + output_tokens,
                    "totalCost": cost_usd,
                },
            },
        }
        self._send([event])

    def record_score(
        self,
        *,
        trace_id: str,
        name: str,
        value: float,
        comment: str | None = None,
    ) -> None:
        event: dict[str, Any] = {
            "id": str(new_id()),
            "type": "score-create",
            "timestamp": datetime.now(UTC).isoformat(),
            "body": {
                "id": str(new_id()),
                "traceId": trace_id,
                "name": name,
                "value": value,
                "comment": comment,
            },
        }
        self._send([event])

    def _send(self, batch: list[dict[str, Any]]) -> None:
        try:
            with httpx.Client(
                auth=self._auth, timeout=self._timeout_s, transport=self._transport
            ) as client:
                client.post(self._url, json={"batch": batch})
        except Exception as exc:
            _logger.warning("langfuse_ingestion_failed", error=type(exc).__name__)


class LangfuseProvider:
    """Decorator around an `LLMProvider` that records generations to Langfuse."""

    def __init__(
        self,
        inner: LLMProvider,
        client: LangfuseClient,
        *,
        prompt_version: str = "v1",
    ) -> None:
        self._inner = inner
        self._client = client
        self._prompt_version = prompt_version

    def complete(self, request: LLMRequest) -> LLMResponse:
        started_at = datetime.now(UTC)
        response = self._inner.complete(request)
        ended_at = datetime.now(UTC)
        trace_id = current_trace_id() or str(new_id())
        self._client.record_generation(
            trace_id=trace_id,
            model=response.model,
            prompt_version=self._prompt_version,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            cost_usd=float(response.cost_usd),
            started_at=started_at,
            ended_at=ended_at,
        )
        return response


def wrap_with_langfuse(
    provider: LLMProvider,
    settings: Settings,
    *,
    prompt_version: str = "v1",
) -> LLMProvider:
    """Wrap `provider` with Langfuse when configured; otherwise return `provider` unchanged."""
    if (
        not settings.langfuse_host
        or not settings.langfuse_public_key
        or settings.langfuse_secret_key is None
    ):
        return provider
    secret = settings.langfuse_secret_key.get_secret_value()
    if not secret:
        return provider
    client = LangfuseClient(
        host=str(settings.langfuse_host),
        public_key=settings.langfuse_public_key,
        secret_key=secret,
    )
    return LangfuseProvider(provider, client, prompt_version=prompt_version)
