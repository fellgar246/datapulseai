"""The shipped scenario files, applied to generated data through the fault engine."""

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest

from datapulse_simulator.clock import TICK
from datapulse_simulator.faults import (
    DEFAULT_MUTATIONS,
    FaultEngine,
    InMemoryFaultLog,
    Scenario,
    TickBatch,
    load_scenarios,
)
from datapulse_simulator.generators import (
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 2026

_CUSTOMERS = generate_customers(seed=SEED, count=300, start=START)
_PRODUCTS = generate_products(seed=SEED, count=60, start=START)


@cache
def history(tick: int) -> TickBatch:
    """The unmutated batch of `tick`."""
    tick_start = START + tick * TICK
    orders = generate_orders(
        seed=SEED, tick=tick, tick_start=tick_start, customers=_CUSTOMERS, products=_PRODUCTS
    )
    payments = generate_payments(seed=SEED, tick=tick, tick_start=tick_start, orders=orders)
    return TickBatch.from_entities(tick, tick_start, orders=orders, payments=payments)


@pytest.fixture(scope="module")
def scenarios() -> dict[str, Scenario]:
    return load_scenarios(SCENARIOS_DIR)


def _run(scenario: Scenario, ticks: range) -> tuple[dict[int, TickBatch], InMemoryFaultLog]:
    log = InMemoryFaultLog()
    engine = FaultEngine(seed=SEED, log=log, mutations=DEFAULT_MUTATIONS, history=history)
    engine.activate(scenario)
    return {tick: engine.apply(history(tick)) for tick in ticks}, log


@pytest.mark.unit
def test_the_first_four_scenarios_ship_and_validate(scenarios: dict[str, Scenario]) -> None:
    assert {
        "schema_drift_amount",
        "duplicate_batch_retry",
        "late_payments",
        "null_customer_fk",
    } <= set(scenarios)
    for scenario in (item for item in scenarios.values() if item.mutation.type != "alter_model"):
        assert scenario.mutation.type in DEFAULT_MUTATIONS
        assert scenario.ground_truth.affected
        assert scenario.expected.detection_kinds
        assert scenario.expected.acceptable_actions


@pytest.mark.unit
def test_schema_drift_amount_renames_amount_and_reports_cents(
    scenarios: dict[str, Scenario],
) -> None:
    scenario = scenarios["schema_drift_amount"]
    batches, log = _run(scenario, range(28, 34))

    for tick, batch in batches.items():
        original = history(tick).rows("orders")
        rows = batch.rows("orders")
        if tick < 30:
            assert rows == original
            continue
        assert all("amount" not in row for row in rows)
        assert [row["amount_cents"] for row in rows] == [
            int(row["amount"] * 100) for row in original
        ]
        assert [{k: v for k, v in r.items() if k != "amount_cents"} for r in rows] == [
            {k: v for k, v in r.items() if k != "amount"} for r in original
        ]
        assert batch.rows("payments") == history(tick).rows("payments")

    assert [r.tick for r in log.records()] == [30, 31, 32, 33]
    assert all(r.category == "schema_change" for r in log.records())


@pytest.mark.unit
def test_duplicate_batch_retry_resends_the_previous_hour_of_orders(
    scenarios: dict[str, Scenario],
) -> None:
    scenario = scenarios["duplicate_batch_retry"]
    batches, log = _run(scenario, range(18, 23))

    previous, retried = history(19).rows("orders"), batches[20].rows("orders")
    resent = retried[len(history(20).rows("orders")) :]
    assert retried[: len(history(20).rows("orders"))] == history(20).rows("orders")
    assert [r["order_id"] for r in resent] == [r["order_id"] for r in previous]
    assert all(
        r["updated_at"] == p["updated_at"] + TICK for r, p in zip(resent, previous, strict=True)
    )
    assert all(history(20).tick_start <= r["updated_at"] < history(21).tick_start for r in resent)
    assert [{**r, "updated_at": None} for r in resent] == [
        {**p, "updated_at": None} for p in previous
    ]

    delivered = Counter(r["order_id"] for b in batches.values() for r in b.rows("orders"))
    assert {i for i, n in delivered.items() if n == 2} == {r["order_id"] for r in previous}
    assert all(batches[t] == history(t) for t in (18, 19, 21, 22))

    [record] = log.records()
    assert (record.tick, record.rows_affected) == (20, len(previous))
    assert record.details == {"resent_ticks": [19]}


@pytest.mark.unit
def test_late_payments_arrive_six_hours_late_exactly_once(
    scenarios: dict[str, Scenario],
) -> None:
    scenario = scenarios["late_payments"]
    batches, log = _run(scenario, range(20, 42))

    generated = [p["payment_id"] for t in range(20, 42) for p in history(t).rows("payments")]
    delivered = [p["payment_id"] for b in batches.values() for p in b.rows("payments")]
    assert sorted(delivered) == sorted(generated)
    assert len(set(delivered)) == len(delivered)

    for tick in range(24, 30):
        assert batches[tick].rows("payments") == ()
        released = batches[tick + 6].rows("payments")[len(history(tick + 6).rows("payments")) :]
        original = history(tick).rows("payments")
        assert [r["payment_id"] for r in released] == [r["payment_id"] for r in original]
        assert all(
            r["updated_at"] == o["updated_at"] + 6 * TICK and r["created_at"] == o["created_at"]
            for r, o in zip(released, original, strict=True)
        )
    for tick in (*range(20, 24), *range(36, 42)):
        assert batches[tick] == history(tick)
    assert all(batches[t].rows("orders") == history(t).rows("orders") for t in batches)

    records = {r.tick: r for r in log.records()}
    assert sorted(records) == list(range(24, 36))
    assert records[24].rows_affected == len(history(24).rows("payments"))
    assert records[24].details == {"held_back": records[24].rows_affected, "released": 0}
    assert records[30].rows_affected == 0
    assert records[30].details["released_from_tick"] == 24


@pytest.mark.unit
def test_null_customer_fk_nulls_thirty_percent_of_orders_in_the_window(
    scenarios: dict[str, Scenario],
) -> None:
    scenario = scenarios["null_customer_fk"]
    batches, log = _run(scenario, range(22, 33))

    for tick, batch in batches.items():
        rows, original = batch.rows("orders"), history(tick).rows("orders")
        nulls = [r for r in rows if r["customer_id"] is None]
        if 24 <= tick <= 30:
            assert len(nulls) == round(len(original) * 0.3)
            assert all(
                r["customer_id"] in (None, o["customer_id"])
                for r, o in zip(rows, original, strict=True)
            )
        else:
            assert rows == original

    total = sum(len(history(t).rows("orders")) for t in range(24, 31))
    nulled = sum(r.rows_affected for r in log.records())
    assert Decimal(nulled) / total == pytest.approx(Decimal("0.3"), abs=Decimal("0.01"))
    assert [r.tick for r in log.records()] == list(range(24, 31))
