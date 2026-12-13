"""Amazon SNS implementation of `Notifier` for publishing domain events."""

import importlib
import json
from typing import Any, Protocol

from datapulse_core.errors import ConfigurationError, DependencyUnavailableError
from datapulse_core.models import DomainEvent

__all__ = ["SnsClient", "SnsNotifier"]


class SnsClient(Protocol):
    """Minimal boto3 SNS client surface required by `SnsNotifier`."""

    def publish(self, **kwargs: Any) -> dict[str, Any]: ...


class SnsNotifier:
    """Publish `DomainEvent` envelopes to an Amazon SNS topic."""

    def __init__(
        self,
        topic_arn: str,
        *,
        region: str = "us-east-1",
        client: SnsClient | None = None,
    ) -> None:
        self._topic_arn = topic_arn
        self._region = region
        self._client = client

    def _get_client(self) -> SnsClient:
        if self._client is not None:
            return self._client
        try:
            boto3 = importlib.import_module("boto3")
        except ImportError as exc:
            raise ConfigurationError("boto3 is required for SnsNotifier") from exc
        self._client = boto3.client("sns", region_name=self._region)
        assert self._client is not None
        return self._client

    def notify(self, event: DomainEvent) -> None:
        payload = json.dumps(event.model_dump(mode="json"), sort_keys=True)
        try:
            self._get_client().publish(
                TopicArn=self._topic_arn,
                Message=payload,
                Subject=f"datapulse:{event.name}",
                MessageAttributes={
                    "event_name": {"DataType": "String", "StringValue": event.name},
                    "event_id": {"DataType": "String", "StringValue": str(event.event_id)},
                },
            )
        except Exception as exc:
            raise DependencyUnavailableError(
                f"SNS publish failed for {event.name}: {type(exc).__name__}"
            ) from exc
