"""Payment generator for one tick.

Every order gets exactly one payment attempt for its full amount. Payments of
cancelled orders fail; the rest are captured. A payment is processed a few seconds
to a few minutes after its order, but always within the same tick, so each tick's
payments are complete when the tick ends.

Payment IDs look like those of an external payment provider (`pay_` plus 16 hex
digits), which keeps them clearly apart from the numeric order IDs.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import PAYMENT_METHODS, Order, Payment, PaymentMethod
from datapulse_simulator.generators._random import derive_rng, require_aware

__all__ = ["DEFAULT_METHOD_WEIGHTS", "MAX_PROCESSING_DELAY", "generate_payments"]

DEFAULT_METHOD_WEIGHTS: Mapping[PaymentMethod, float] = MappingProxyType(
    {"card": 0.70, "paypal": 0.18, "bank_transfer": 0.07, "gift_card": 0.05}
)

MAX_PROCESSING_DELAY = timedelta(minutes=5)
"""Longest time between an order and its payment, unless the tick ends first."""


def generate_payments(
    *,
    seed: int,
    tick: int,
    tick_start: datetime,
    orders: Sequence[Order],
    method_weights: Mapping[PaymentMethod, float] = DEFAULT_METHOD_WEIGHTS,
) -> list[Payment]:
    """Generate one payment per order of `tick`, sorted by processing time.

    Raises:
        InvalidInputError: If `tick` is negative, `tick_start` is naive, an order
            falls outside the tick, or `method_weights` is invalid.
    """
    if tick < 0:
        raise InvalidInputError("tick must not be negative", context={"tick": tick})
    require_aware("tick_start", tick_start)
    methods: list[PaymentMethod] = [m for m in PAYMENT_METHODS if m in method_weights]
    weights = [method_weights[m] for m in methods]
    if set(method_weights) - set(PAYMENT_METHODS) or not any(w > 0 for w in weights):
        raise InvalidInputError(
            "method_weights must use known methods and have a positive weight",
            context={"supported": list(PAYMENT_METHODS)},
        )
    if any(not w >= 0 for w in weights):
        raise InvalidInputError("payment method weights must not be negative")

    hour_start = tick_start.astimezone(UTC)
    last_second = hour_start + TICK - timedelta(seconds=1)
    outside = [o.order_id for o in orders if not hour_start <= o.created_at <= last_second]
    if outside:
        raise InvalidInputError(
            "orders must belong to the tick", context={"tick": tick, "order_ids": outside[:10]}
        )

    rng = derive_rng(seed, f"payments:{tick}")
    max_delay = int(MAX_PROCESSING_DELAY.total_seconds())
    payments: list[Payment] = []
    for order in orders:
        processed_at = min(
            order.created_at + timedelta(seconds=rng.randint(1, max_delay)), last_second
        )
        payments.append(
            Payment(
                payment_id=f"pay_{rng.getrandbits(64):016x}",
                order_id=order.order_id,
                amount=order.amount,
                currency=order.currency,
                method=rng.choices(methods, weights=weights)[0],
                status="failed" if order.status == "cancelled" else "captured",
                created_at=processed_at,
                updated_at=processed_at,
            )
        )
    payments.sort(key=lambda p: (p.created_at, p.payment_id))
    return payments
