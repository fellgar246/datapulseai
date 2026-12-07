import json

import httpx
import pytest
from structlog.testing import capture_logs

from datapulse_core.events import EventBus, incident_opened_event
from datapulse_core.ids import new_id
from datapulse_core.notifiers import LogNotifier, WebhookNotifier, webhook
from datapulse_core.testing import InMemoryNotifier

pytestmark = pytest.mark.unit


def test_webhook_retries_three_times_and_the_bus_continues(monkeypatch: pytest.MonkeyPatch) -> None:
    event = incident_opened_event(
        incident_id=new_id(), severity="medium", candidate_root="raw.orders"
    )
    attempts: list[httpx.Request] = []
    delays: list[float] = []
    monkeypatch.setattr(webhook, "sleep", delays.append)

    def unavailable(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        if len(attempts) == 2:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(503)

    subscriber = InMemoryNotifier()
    with httpx.Client(transport=httpx.MockTransport(unavailable)) as client, capture_logs() as logs:
        EventBus(
            [WebhookNotifier("https://events.test/secret", client), subscriber, LogNotifier()]
        ).publish(event)

    assert len(attempts) == 4
    assert delays == [0.25, 0.5, 1.0]
    assert {request.headers["Idempotency-Key"] for request in attempts} == {str(event.event_id)}
    assert [json.loads(request.content) for request in attempts] == [
        event.model_dump(mode="json")
    ] * 4
    assert subscriber.events == [event]
    failure, delivered = logs
    assert failure["event"] == "domain_event_delivery_failed"
    assert failure["event_id"] == str(event.event_id)
    assert "secret" not in str(failure)
    assert delivered["event"] == "domain_event"
    assert delivered["event_name"] == event.name
    assert delivered["payload"] == event.payload


def test_webhook_stops_retrying_after_success(monkeypatch: pytest.MonkeyPatch) -> None:
    event = incident_opened_event(incident_id=new_id(), severity="high", candidate_root=None)
    statuses = iter([503, 204])
    delays: list[float] = []
    monkeypatch.setattr(webhook, "sleep", delays.append)
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(next(statuses)))
    ) as client:
        WebhookNotifier("https://events.test/hooks", client).notify(event)
    assert delays == [0.25]
