"""Exercise the limits independently of the database and provider."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from datapulse_agents.runtime.budget import BudgetLimit, BudgetLimits, BudgetUsage

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("limit", "at_limit", "over_limit"),
    [
        ("max_steps", BudgetUsage(2, 0, Decimal(0)), BudgetUsage(3, 0, Decimal(0))),
        ("max_tokens", BudgetUsage(1, 10, Decimal(0)), BudgetUsage(1, 11, Decimal(0))),
        ("max_cost_usd", BudgetUsage(1, 0, Decimal("0.03")), BudgetUsage(1, 0, Decimal("0.031"))),
    ],
)
def test_exact_limits_stop_the_next_step(
    limit: BudgetLimit, at_limit: BudgetUsage, over_limit: BudgetUsage
) -> None:
    limits = BudgetLimits(max_steps=2, max_tokens=10, max_cost_usd=Decimal("0.03"))

    assert limits.check(at_limit) is None
    before = limits.check(at_limit, before_step=True)
    after = limits.check(over_limit)
    assert before is not None
    assert after is not None
    assert before.limit == after.limit == limit
    assert before.used == before.maximum
    assert after.used > after.maximum


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("max_steps", 0),
        ("max_tokens", -1),
        ("max_cost_usd", Decimal("-0.01")),
        ("max_cost_usd", Decimal("Infinity")),
    ],
)
def test_limits_reject_invalid_configuration(field: str, invalid: object) -> None:
    values: dict[str, object] = {
        "max_steps": 2,
        "max_tokens": 10,
        "max_cost_usd": Decimal("0.03"),
    }
    values[field] = invalid
    with pytest.raises(ValidationError, match=field):
        BudgetLimits.model_validate(values)
