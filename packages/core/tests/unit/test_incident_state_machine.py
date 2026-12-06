from itertools import product

import pytest

from datapulse_core.errors import InvalidTransitionError
from datapulse_core.incidents.state_machine import ActorType, validate_transition
from datapulse_core.models import IncidentStatus, literal_values

pytestmark = pytest.mark.unit

ALLOWED = (
    ("open", "triaging", "system"),
    ("triaging", "investigating", "agent"),
    ("triaging", "resolved", "agent"),
    ("investigating", "proposed", "agent"),
    ("investigating", "escalated", "system"),
    ("proposed", "approved", "human"),
    ("proposed", "rejected", "human"),
    ("rejected", "investigating", "system"),
    ("approved", "executing", "system"),
    ("executing", "verifying", "system"),
    ("verifying", "resolved", "system"),
    ("verifying", "rolled_back", "system"),
    ("rolled_back", "investigating", "system"),
    ("escalated", "resolved", "human"),
)
STATES = literal_values(IncidentStatus)


@pytest.mark.parametrize(("current", "target", "actor_type"), ALLOWED)
def test_all_documented_transitions_are_allowed(
    current: IncidentStatus, target: IncidentStatus, actor_type: ActorType
) -> None:
    validate_transition(current, target, actor_type)


@pytest.mark.parametrize(
    ("current", "target", "actor_type"),
    [case for case in product(STATES, STATES, ("agent", "human", "system")) if case not in ALLOWED],
)
def test_every_other_transition_or_actor_is_rejected(
    current: IncidentStatus, target: IncidentStatus, actor_type: ActorType
) -> None:
    with pytest.raises(InvalidTransitionError) as raised:
        validate_transition(current, target, actor_type)

    assert raised.value.code == "invalid_transition"
    assert raised.value.status == 409
    assert raised.value.context == {"from": current, "to": target, "actor_type": actor_type}
