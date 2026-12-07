"""Deliver domain events to the structured application log."""

from datapulse_core.logging import get_logger
from datapulse_core.models import DomainEvent

_logger = get_logger(__name__)


class LogNotifier:
    def notify(self, event: DomainEvent) -> None:
        _logger.info(
            "domain_event",
            event_name=event.name,
            event_id=str(event.event_id),
            occurred_at=event.occurred_at.isoformat(),
            payload=event.payload,
        )
