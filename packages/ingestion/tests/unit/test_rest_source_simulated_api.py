"""`RestSource` against the simulated payments API, including its injected failures."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from datapulse_ingestion.sources import RestSource
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import Payment
from datapulse_simulator.generators import (
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)
from datapulse_simulator.sinks import ChaosConfig, InMemoryPaymentStore, create_app

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 11


class PaymentRecord(BaseModel):
    payment_id: str


def _payments(ticks: range) -> list[Payment]:
    customers = generate_customers(seed=SEED, count=80, start=START)
    products = generate_products(seed=SEED, count=20, start=START)
    payments: list[Payment] = []
    for tick in ticks:
        tick_start = START + tick * TICK
        orders = generate_orders(
            seed=SEED, tick=tick, tick_start=tick_start, customers=customers, products=products
        )
        payments += generate_payments(seed=SEED, tick=tick, tick_start=tick_start, orders=orders)
    return payments


async def _no_latency(_: float) -> None:
    return None


@pytest.mark.unit
def test_every_payment_arrives_despite_a_flaky_api() -> None:
    payments = _payments(range(16, 22))
    chaos = ChaosConfig(error_rate=0.3, error_status=503, seed=5)
    waits: list[float] = []
    with TestClient(
        create_app(InMemoryPaymentStore(payments), chaos=chaos, sleep=_no_latency)
    ) as api:
        source = RestSource(api, contract=PaymentRecord, page_size=25, sleep=waits.append)

        batches = list(source.extract(None, "run-1"))

    extracted = [r["payment_id"] for b in batches for r in b.records]
    assert sorted(extracted) == sorted(p.payment_id for p in payments)
    assert len(extracted) == len(set(extracted))
    assert waits  # some requests failed and were retried
    record = next(r for b in batches for r in b.records if r["payment_id"] == extracted[0])
    assert set(record) == {
        "payment_id",
        "order_id",
        "amount",
        "currency",
        "method",
        "status",
        "created_at",
        "updated_at",
    }


@pytest.mark.unit
def test_since_returns_only_later_payments() -> None:
    payments = _payments(range(16, 20))
    watermark = START + 18 * TICK
    with TestClient(create_app(InMemoryPaymentStore(payments))) as api:
        source = RestSource(api, contract=PaymentRecord, page_size=10)

        extracted = [r["payment_id"] for b in source.extract(watermark, "run-1") for r in b.records]

    assert sorted(extracted) == sorted(p.payment_id for p in payments if p.updated_at > watermark)
    assert extracted
