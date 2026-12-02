"""Tests for the per-tick order generator."""

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import Customer, Order, Product, fingerprint
from datapulse_simulator.generators import (
    DEFAULT_PROFILE,
    OrderProfile,
    expected_orders,
    generate_customers,
    generate_orders,
    generate_products,
)
from datapulse_simulator.generators.orders import ORDER_ID_STRIDE

START = datetime(2026, 1, 5, tzinfo=UTC)  # a Monday
WEEK = 168
SEED = 42


@pytest.fixture(scope="module")
def customers() -> list[Customer]:
    return generate_customers(seed=SEED, count=400, start=START)


@pytest.fixture(scope="module")
def products() -> list[Product]:
    return generate_products(seed=SEED, count=120, start=START)


def _week(
    customers: list[Customer], products: list[Product], profile: OrderProfile = DEFAULT_PROFILE
) -> list[list[Order]]:
    return [
        generate_orders(
            seed=SEED,
            tick=tick,
            tick_start=START + tick * TICK,
            customers=customers,
            products=products,
            profile=profile,
        )
        for tick in range(WEEK)
    ]


@pytest.mark.unit
def test_hourly_volume_follows_the_daily_and_weekly_profile(
    customers: list[Customer], products: list[Product]
) -> None:
    counts = [len(orders) for orders in _week(customers, products)]
    expected = [expected_orders(DEFAULT_PROFILE, START + tick * TICK) for tick in range(WEEK)]

    # Every hour lies within 4 standard deviations of its Poisson mean.
    for count, mean in zip(counts, expected, strict=True):
        assert abs(count - mean) <= 4 * math.sqrt(mean) + 1
    # The week as a whole matches the profile closely.
    assert sum(counts) == pytest.approx(sum(expected), rel=0.03)
    # Evening peaks beat the night, and Saturday beats Monday.
    by_hour = [sum(counts[day * 24 + hour] for day in range(7)) for hour in range(24)]
    assert by_hour[20] > 5 * by_hour[3]
    assert sum(counts[5 * 24 : 6 * 24]) > sum(counts[0:24])


@pytest.mark.unit
def test_a_custom_profile_reshapes_the_week(
    customers: list[Customer], products: list[Product]
) -> None:
    hourly = tuple(0.0 if hour < 12 else 1.0 for hour in range(24))
    weekly = (1.0, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0)
    profile = OrderProfile(base_orders_per_hour=40.0, hourly=hourly, weekly=weekly)

    counts = [len(orders) for orders in _week(customers, products, profile)]

    for tick, count in enumerate(counts):
        day, hour = divmod(tick, 24)
        if hour < 12 or day >= 5:
            assert count == 0, f"tick {tick} should be empty"
        else:
            assert count > 0, f"tick {tick} should have orders"


@pytest.mark.unit
def test_each_tick_is_reproducible_on_its_own(
    customers: list[Customer], products: list[Product]
) -> None:
    week = _week(customers, products)

    tick_30 = generate_orders(
        seed=SEED,
        tick=30,
        tick_start=START + 30 * TICK,
        customers=customers,
        products=products,
    )

    assert fingerprint(tick_30) == fingerprint(week[30])
    assert fingerprint(week[30]) != fingerprint(week[31])


@pytest.mark.unit
def test_a_different_seed_changes_the_orders(
    customers: list[Customer], products: list[Product]
) -> None:
    def tick_10(seed: int) -> list[Order]:
        return generate_orders(
            seed=seed,
            tick=10,
            tick_start=START + 10 * TICK,
            customers=customers,
            products=products,
        )

    assert fingerprint(tick_10(1)) != fingerprint(tick_10(2))


@pytest.mark.unit
def test_orders_are_consistent_with_the_catalogs(
    customers: list[Customer], products: list[Product]
) -> None:
    by_customer = {c.customer_id: c for c in customers}
    by_product = {p.product_id: p for p in products}

    for tick, orders in enumerate(_week(customers, products)[:48]):
        hour_start = START + tick * TICK
        assert [o.order_id for o in orders] == [
            tick * ORDER_ID_STRIDE + n for n in range(1, len(orders) + 1)
        ]
        assert [o.created_at for o in orders] == sorted(o.created_at for o in orders)
        for order in orders:
            customer = by_customer[order.customer_id]
            product = by_product[order.product_id]
            assert order.country == customer.country
            assert product.is_active
            assert order.amount == product.price * order.quantity
            assert order.currency == "USD"
            assert 1 <= order.quantity <= 4
            assert hour_start <= order.created_at < hour_start + TICK
            assert order.updated_at == order.created_at


@pytest.mark.unit
def test_orders_spread_over_countries_and_channels(
    customers: list[Customer], products: list[Product]
) -> None:
    orders = [o for tick in _week(customers, products) for o in tick]

    assert len({o.country for o in orders}) == 6
    assert {o.channel for o in orders} == {"web", "mobile_app", "marketplace"}
    web_share = sum(o.channel == "web" for o in orders) / len(orders)
    assert web_share == pytest.approx(0.5, abs=0.03)
    cancelled_share = sum(o.status == "cancelled" for o in orders) / len(orders)
    assert cancelled_share == pytest.approx(0.03, abs=0.01)


@pytest.mark.unit
@pytest.mark.parametrize(("rate", "status"), [(0.0, "placed"), (1.0, "cancelled")])
def test_failed_payment_rate_controls_cancellations(
    customers: list[Customer], products: list[Product], rate: float, status: str
) -> None:
    profile = OrderProfile(failed_payment_rate=rate)

    orders = generate_orders(
        seed=SEED,
        tick=20,
        tick_start=START + 20 * TICK,
        customers=customers,
        products=products,
        profile=profile,
    )

    assert orders
    assert {o.status for o in orders} == {status}


@pytest.mark.unit
def test_channel_weight_order_does_not_change_the_output(
    customers: list[Customer], products: list[Product]
) -> None:
    forward = OrderProfile(channel_weights={"web": 1.0, "marketplace": 1.0})
    backward = OrderProfile(channel_weights={"marketplace": 1.0, "web": 1.0})

    def tick_12(profile: OrderProfile) -> list[Order]:
        return generate_orders(
            seed=SEED,
            tick=12,
            tick_start=START + 12 * TICK,
            customers=customers,
            products=products,
            profile=profile,
        )

    assert tick_12(forward) == tick_12(backward)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        ({"base_orders_per_hour": -1.0}, "base_orders_per_hour"),
        ({"hourly": (1.0,) * 23}, "hourly"),
        ({"hourly": (-1.0,) + (1.0,) * 23}, "hourly"),
        ({"weekly": (1.0,) * 6}, "weekly"),
        ({"channel_weights": {"phone": 1.0}}, "channel_weights"),
        ({"channel_weights": {"web": 0.0}}, "channel_weights"),
        ({"channel_weights": {"web": 1.0, "marketplace": -1.0}}, "channel weights"),
        ({"quantity_weights": ()}, "quantity_weights"),
        ({"quantity_weights": (0.0, 0.0)}, "positive weight"),
        ({"failed_payment_rate": 1.5}, "failed_payment_rate"),
    ],
)
def test_invalid_profiles_are_rejected(overrides: dict[str, object], problem: str) -> None:
    with pytest.raises(InvalidInputError) as raised:
        OrderProfile(**overrides)  # type: ignore[arg-type]

    problems = raised.value.context["problems"]
    assert isinstance(problems, list)
    assert any(problem in str(p) for p in problems)  # type: ignore[reportUnknownVariableType]


@pytest.mark.unit
def test_invalid_arguments_are_rejected(customers: list[Customer], products: list[Product]) -> None:
    inactive = [replace(p, is_active=False) for p in products]
    cases: list[tuple[dict[str, object], str]] = [
        ({"tick": -1}, "tick must not be negative"),
        ({"tick_start": datetime(2026, 1, 5)}, "timezone-aware"),
        ({"customers": []}, "at least one customer"),
        ({"products": inactive}, "at least one active product"),
        ({"profile": OrderProfile(base_orders_per_hour=2e6)}, "too many orders"),
    ]
    for overrides, message in cases:
        arguments: dict[str, object] = {
            "seed": SEED,
            "tick": 0,
            "tick_start": START + timedelta(hours=20),
            "customers": customers,
            "products": products,
            **overrides,
        }
        with pytest.raises(InvalidInputError, match=message):
            generate_orders(**arguments)  # type: ignore[arg-type]
