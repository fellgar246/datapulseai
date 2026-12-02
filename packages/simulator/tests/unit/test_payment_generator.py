"""Tests for the per-tick payment generator."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import Order, fingerprint
from datapulse_simulator.generators import (
    OrderProfile,
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)
from datapulse_simulator.generators.payments import MAX_PROCESSING_DELAY

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 42
TICK_NO = 19
TICK_START = START + TICK_NO * TICK
PAYMENT_ID = re.compile(r"^pay_[0-9a-f]{16}$")


@pytest.fixture(scope="module")
def orders() -> list[Order]:
    orders = generate_orders(
        seed=SEED,
        tick=TICK_NO,
        tick_start=TICK_START,
        customers=generate_customers(seed=SEED, count=300, start=START),
        products=generate_products(seed=SEED, count=80, start=START),
        profile=OrderProfile(failed_payment_rate=0.2),
    )
    assert len(orders) > 50
    return orders


@pytest.mark.unit
def test_every_order_gets_exactly_one_matching_payment(orders: list[Order]) -> None:
    payments = generate_payments(seed=SEED, tick=TICK_NO, tick_start=TICK_START, orders=orders)
    by_order = {o.order_id: o for o in orders}

    assert sorted(p.order_id for p in payments) == sorted(by_order)
    for payment in payments:
        order = by_order[payment.order_id]
        assert payment.amount == order.amount
        assert payment.currency == order.currency
        assert (payment.status == "failed") == (order.status == "cancelled")
        assert order.created_at <= payment.created_at <= order.created_at + MAX_PROCESSING_DELAY
        assert TICK_START <= payment.created_at < TICK_START + TICK
        assert payment.updated_at == payment.created_at
        assert PAYMENT_ID.match(payment.payment_id)
    assert len({p.payment_id for p in payments}) == len(payments)
    assert [p.created_at for p in payments] == sorted(p.created_at for p in payments)
    assert {p.status for p in payments} == {"captured", "failed"}


@pytest.mark.unit
def test_payments_are_reproducible(orders: list[Order]) -> None:
    def run(seed: int) -> str:
        return fingerprint(
            generate_payments(seed=seed, tick=TICK_NO, tick_start=TICK_START, orders=orders)
        )

    assert run(SEED) == run(SEED)
    assert run(SEED) != run(SEED + 1)


@pytest.mark.unit
def test_payments_never_spill_into_the_next_tick(orders: list[Order]) -> None:
    last_second = TICK_START + TICK - timedelta(seconds=1)
    late_order = replace(orders[0], created_at=last_second, updated_at=last_second)

    [payment] = generate_payments(
        seed=SEED, tick=TICK_NO, tick_start=TICK_START, orders=[late_order]
    )

    assert payment.created_at == last_second


@pytest.mark.unit
def test_method_weights_restrict_the_methods(orders: list[Order]) -> None:
    payments = generate_payments(
        seed=SEED,
        tick=TICK_NO,
        tick_start=TICK_START,
        orders=orders,
        method_weights={"paypal": 1.0, "gift_card": 0.0},
    )

    assert {p.method for p in payments} == {"paypal"}


@pytest.mark.unit
def test_no_orders_means_no_payments() -> None:
    assert generate_payments(seed=SEED, tick=0, tick_start=START, orders=[]) == []


@pytest.mark.unit
def test_invalid_arguments_are_rejected(orders: list[Order]) -> None:
    early = replace(orders[0], created_at=TICK_START - timedelta(seconds=1))
    cases: list[tuple[dict[str, object], str]] = [
        ({"tick": -1}, "tick must not be negative"),
        ({"tick_start": datetime(2026, 1, 5, 19)}, "timezone-aware"),
        ({"orders": [early]}, "orders must belong to the tick"),
        ({"method_weights": {"cash": 1.0}}, "known methods"),
        ({"method_weights": {"card": 0.0}}, "positive weight"),
        ({"method_weights": {"card": 1.0, "paypal": -1.0}}, "must not be negative"),
    ]
    for overrides, message in cases:
        arguments: dict[str, object] = {
            "seed": SEED,
            "tick": TICK_NO,
            "tick_start": TICK_START,
            "orders": orders,
            **overrides,
        }
        with pytest.raises(InvalidInputError, match=message):
            generate_payments(**arguments)  # type: ignore[arg-type]
