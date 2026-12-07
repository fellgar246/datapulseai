"""Post a domain event to a configured HTTP endpoint with bounded retries."""

from time import sleep

import httpx

from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.models import DomainEvent

_BACKOFF_SECONDS = (0.25, 0.5, 1.0)


class WebhookNotifier:
    def __init__(self, url: str, client: httpx.Client) -> None:
        self._url = url
        self._client = client

    def notify(self, event: DomainEvent) -> None:
        message = event.model_dump(mode="json")
        for delay in (0.0, *_BACKOFF_SECONDS):
            if delay:
                sleep(delay)
            try:
                with self._client.stream(
                    "POST",
                    self._url,
                    json=message,
                    timeout=2.0,
                    follow_redirects=False,
                    headers={"Idempotency-Key": str(event.event_id)},
                ) as response:
                    response.raise_for_status()
            except httpx.HTTPError:
                continue
            return
        raise DependencyUnavailableError("webhook delivery exhausted its retry budget")
