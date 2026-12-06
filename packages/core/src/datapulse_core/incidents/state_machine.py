"""Allowed incident state changes and the actors that may perform them."""

from typing import Literal

from datapulse_core.errors import InvalidTransitionError
from datapulse_core.models import IncidentStatus

type ActorType = Literal["system", "agent", "human"]

_TRANSITIONS: dict[tuple[IncidentStatus, IncidentStatus], ActorType] = {
    ("open", "triaging"): "system",
    ("triaging", "investigating"): "agent",
    ("triaging", "resolved"): "agent",
    ("investigating", "proposed"): "agent",
    ("investigating", "escalated"): "system",
    ("proposed", "approved"): "human",
    ("proposed", "rejected"): "human",
    ("rejected", "investigating"): "system",
    ("approved", "executing"): "system",
    ("executing", "verifying"): "system",
    ("verifying", "resolved"): "system",
    ("verifying", "rolled_back"): "system",
    ("rolled_back", "investigating"): "system",
    ("escalated", "resolved"): "human",
}


def validate_transition(
    current: IncidentStatus, target: IncidentStatus, actor_type: ActorType
) -> None:
    """Reject unavailable edges and transitions attempted by the wrong actor type."""
    required_actor = _TRANSITIONS.get((current, target))
    if required_actor is None or required_actor != actor_type:
        raise InvalidTransitionError(
            f"cannot transition an incident from {current} to {target} as {actor_type}",
            context={"from": current, "to": target, "actor_type": actor_type},
        )
