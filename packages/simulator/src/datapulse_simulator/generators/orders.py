"""Order generator for one tick.

The number of orders in a tick is Poisson-distributed around

    base_orders_per_hour * hourly[hour of day] * weekly[day of week]

using UTC time, so volume follows a daily curve (quiet nights, lunch and evening
peaks) and a weekly one (busier weekends). Each order belongs to a random customer
from the catalog, inherits that customer's country, and buys one active product.

Orders of a tick depend only on the seed, the tick, its start time, the catalogs
and the profile, never on earlier ticks, so any tick can be regenerated on its own
(for retries and backfills) with identical rows.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import CHANNELS, Channel, Customer, Order, Product
from datapulse_simulator.generators._random import derive_rng, poisson, require_aware

__all__ = [
    "DEFAULT_PROFILE",
    "ORDER_ID_STRIDE",
    "OrderProfile",
    "expected_orders",
    "generate_orders",
]

ORDER_ID_STRIDE = 1_000_000
"""Order IDs are `tick * ORDER_ID_STRIDE + n`, so they never collide across ticks."""

_DEFAULT_HOURLY = (
    # 00-05: night
    0.25, 0.15, 0.10, 0.10, 0.12, 0.20,
    # 06-11: morning ramp-up
    0.40, 0.65, 0.85, 1.00, 1.10, 1.25,
    # 12-17: lunch peak, then afternoon
    1.45, 1.35, 1.10, 1.05, 1.10, 1.25,
    # 18-23: evening peak
    1.55, 1.75, 1.80, 1.50, 1.00, 0.55,
)  # fmt: skip
_DEFAULT_WEEKLY = (0.92, 0.95, 0.97, 1.00, 1.08, 1.25, 1.18)  # Monday .. Sunday


def _default_channel_weights() -> Mapping[Channel, float]:
    return MappingProxyType({"web": 0.50, "mobile_app": 0.40, "marketplace": 0.10})


def _default_quantity_weights() -> tuple[float, ...]:
    return (0.70, 0.20, 0.07, 0.03)


@dataclass(frozen=True, slots=True)
class OrderProfile:
    """Configurable shape of the order stream.

    Attributes:
        base_orders_per_hour: Expected orders in an hour whose multipliers are 1.
        hourly: 24 multipliers, one per UTC hour of the day.
        weekly: 7 multipliers, Monday first.
        channel_weights: Relative weight of each sales channel.
        quantity_weights: Relative weight of buying 1, 2, 3, ... units.
        failed_payment_rate: Share of orders whose payment fails; they are cancelled.
    """

    base_orders_per_hour: float = 60.0
    hourly: tuple[float, ...] = _DEFAULT_HOURLY
    weekly: tuple[float, ...] = _DEFAULT_WEEKLY
    channel_weights: Mapping[Channel, float] = field(default_factory=_default_channel_weights)
    quantity_weights: tuple[float, ...] = field(default_factory=_default_quantity_weights)
    failed_payment_rate: float = 0.03

    def __post_init__(self) -> None:
        problems: list[str] = []
        if not self.base_orders_per_hour >= 0:
            problems.append("base_orders_per_hour must not be negative")
        if len(self.hourly) != 24 or not all(m >= 0 for m in self.hourly):
            problems.append("hourly needs 24 non-negative multipliers")
        if len(self.weekly) != 7 or not all(m >= 0 for m in self.weekly):
            problems.append("weekly needs 7 non-negative multipliers")
        if set(self.channel_weights) - set(CHANNELS) or not any(
            w > 0 for w in self.channel_weights.values()
        ):
            problems.append("channel_weights must use known channels and have a positive weight")
        if any(not w >= 0 for w in self.channel_weights.values()):
            problems.append("channel weights must not be negative")
        if not self.quantity_weights or not all(w >= 0 for w in self.quantity_weights):
            problems.append("quantity_weights needs at least one non-negative weight")
        elif not any(w > 0 for w in self.quantity_weights):
            problems.append("quantity_weights needs a positive weight")
        if not 0 <= self.failed_payment_rate <= 1:
            problems.append("failed_payment_rate must be between 0 and 1")
        if problems:
            raise InvalidInputError("invalid order profile", context={"problems": problems})


DEFAULT_PROFILE = OrderProfile()


def expected_orders(profile: OrderProfile, tick_start: datetime) -> float:
    """Return the mean number of orders for the hour starting at `tick_start`."""
    require_aware("tick_start", tick_start)
    moment = tick_start.astimezone(UTC)
    return (
        profile.base_orders_per_hour
        * profile.hourly[moment.hour]
        * profile.weekly[moment.weekday()]
    )


def generate_orders(
    *,
    seed: int,
    tick: int,
    tick_start: datetime,
    customers: Sequence[Customer],
    products: Sequence[Product],
    profile: OrderProfile = DEFAULT_PROFILE,
) -> list[Order]:
    """Generate the orders placed during `tick`, sorted by creation time.

    Raises:
        InvalidInputError: If `tick` is negative, `tick_start` is naive, there are
            no customers or no active products, or the tick would exceed
            `ORDER_ID_STRIDE` orders.
    """
    if tick < 0:
        raise InvalidInputError("tick must not be negative", context={"tick": tick})
    mean = expected_orders(profile, tick_start)
    if not customers:
        raise InvalidInputError("orders need at least one customer")
    active = [p for p in products if p.is_active]
    if not active:
        raise InvalidInputError("orders need at least one active product")

    rng = derive_rng(seed, f"orders:{tick}")
    count = poisson(rng, mean)
    if count >= ORDER_ID_STRIDE:
        raise InvalidInputError(
            "too many orders for one tick", context={"count": count, "limit": ORDER_ID_STRIDE - 1}
        )

    hour_start = tick_start.astimezone(UTC)
    offsets = sorted(rng.randrange(int(TICK.total_seconds())) for _ in range(count))
    # Canonical order, so the caller's mapping order cannot change the output.
    channels: list[Channel] = [c for c in CHANNELS if c in profile.channel_weights]
    channel_weights = [profile.channel_weights[c] for c in channels]
    quantities = range(1, len(profile.quantity_weights) + 1)

    orders: list[Order] = []
    for sequence, offset in enumerate(offsets, start=1):
        customer = rng.choice(customers)
        product = rng.choice(active)
        quantity = rng.choices(quantities, weights=profile.quantity_weights)[0]
        cancelled = rng.random() < profile.failed_payment_rate
        created_at = hour_start + timedelta(seconds=offset)
        orders.append(
            Order(
                order_id=tick * ORDER_ID_STRIDE + sequence,
                customer_id=customer.customer_id,
                product_id=product.product_id,
                quantity=quantity,
                amount=product.price * Decimal(quantity),
                currency="USD",
                country=customer.country,
                channel=rng.choices(channels, weights=channel_weights)[0],
                status="cancelled" if cancelled else "placed",
                created_at=created_at,
                updated_at=created_at,
            )
        )
    return orders
