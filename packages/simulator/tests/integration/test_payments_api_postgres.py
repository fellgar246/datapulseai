"""Integration tests for the payments API backed by Postgres."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import ProgrammingError

from datapulse_core.errors import ConfigurationError
from datapulse_core.testing.postgres import Database
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import Payment
from datapulse_simulator.generators import (
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)
from datapulse_simulator.sinks import API_SCHEMA, PostgresPaymentStore, create_app
from datapulse_simulator.sinks.payments_api import create_app_from_env

pytestmark = pytest.mark.integration

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 11


def _payments(ticks: range) -> list[Payment]:
    customers = generate_customers(seed=SEED, count=100, start=START)
    products = generate_products(seed=SEED, count=30, start=START)
    payments: list[Payment] = []
    for tick in ticks:
        tick_start = START + tick * TICK
        orders = generate_orders(
            seed=SEED, tick=tick, tick_start=tick_start, customers=customers, products=products
        )
        payments += generate_payments(seed=SEED, tick=tick, tick_start=tick_start, orders=orders)
    return payments


def _ordered(payments: list[Payment]) -> list[Payment]:
    return sorted(payments, key=lambda p: (p.updated_at, p.payment_id))


@pytest.fixture(scope="module")
def payments() -> list[Payment]:
    return _payments(range(10, 14))


@pytest.fixture
def simulator_engine(database: Database) -> Iterator[Engine]:
    engine = database.engine_for("datapulse_simulator")
    PostgresPaymentStore(engine).create_tables()
    with engine.begin() as connection:
        connection.execute(text(f"truncate {API_SCHEMA}.payments"))
    yield engine
    engine.dispose()


@pytest.fixture
def store(simulator_engine: Engine) -> PostgresPaymentStore:
    return PostgresPaymentStore(simulator_engine)


@pytest.mark.integration
def test_published_payments_read_back_unchanged_in_order(
    store: PostgresPaymentStore, payments: list[Payment]
) -> None:
    assert store.publish(payments) == len(payments)

    stored = store.page(since=None, after=None, limit=len(payments) + 10)

    assert stored == _ordered(payments)
    assert all(p.updated_at.tzinfo is UTC for p in stored)


@pytest.mark.integration
def test_republishing_writes_only_changed_payments(
    store: PostgresPaymentStore, payments: list[Payment]
) -> None:
    store.publish(payments)

    assert store.publish(payments) == 0
    assert store.publish([replace(payments[3], amount=Decimal("12.34"))]) == 1


@pytest.mark.integration
def test_api_pages_through_every_payment_and_honours_since(
    store: PostgresPaymentStore, payments: list[Payment]
) -> None:
    store.publish(payments)
    boundary = _ordered(payments)[40].updated_at

    with TestClient(create_app(store)) as client:
        everything = _walk(client, limit=33)
        recent = _walk(client, limit=33, since=boundary.isoformat())

    assert everything == [p.payment_id for p in _ordered(payments)]
    assert recent == [p.payment_id for p in _ordered(payments) if p.updated_at > boundary]


@pytest.mark.integration
def test_pages_stay_consistent_while_a_tick_is_published(
    store: PostgresPaymentStore, payments: list[Payment]
) -> None:
    store.publish(payments)
    later = _payments(range(14, 15))

    with TestClient(create_app(store)) as client:
        first = client.get("/payments", params={"limit": 20}).json()
        store.publish(later)
        rest = _walk(client, limit=20, cursor=first["next_cursor"])

    seen = [i["payment_id"] for i in first["data"]] + rest
    assert seen == [p.payment_id for p in _ordered(payments + later)]


@pytest.mark.integration
def test_payments_with_the_same_timestamp_are_split_across_pages_without_loss(
    store: PostgresPaymentStore, payments: list[Payment]
) -> None:
    moment = START + timedelta(days=30)
    same_second = [replace(p, created_at=moment, updated_at=moment) for p in payments[:25]]
    store.publish(same_second)

    with TestClient(create_app(store)) as client:
        seen = _walk(client, limit=4)

    assert seen == sorted(p.payment_id for p in same_second)


@pytest.mark.integration
def test_payment_ids_sort_bytewise(store: PostgresPaymentStore, payments: list[Payment]) -> None:
    moment = START + timedelta(days=40)
    ids = ["pay_B", "pay_a", "pay_Z", "pay__", "pay_0"]
    store.publish([replace(payments[0], payment_id=i, updated_at=moment) for i in ids])

    with TestClient(create_app(store)) as client:
        assert _walk(client, limit=2) == sorted(ids)


@pytest.mark.integration
def test_listing_uses_the_keyset_index(store: PostgresPaymentStore) -> None:
    columns = {
        index["name"]: index["column_names"]
        for index in inspect(store._engine).get_indexes("payments", schema=API_SCHEMA)  # pyright: ignore[reportPrivateUsage]
    }

    assert columns["ix_payments_updated_at_payment_id"] == ["updated_at", "payment_id"]


@pytest.mark.integration
@pytest.mark.parametrize(
    "role", ["datapulse_pipeline", "datapulse_api", "datapulse_agent", "datapulse_executor"]
)
def test_only_the_simulator_can_see_the_payments_store(
    database: Database, store: PostgresPaymentStore, role: str
) -> None:
    engine = database.engine_for(role)
    try:
        with pytest.raises(ProgrammingError, match="permission denied"), engine.connect() as c:
            c.execute(text(f"select count(*) from {API_SCHEMA}.payments"))
    finally:
        engine.dispose()


@pytest.mark.integration
def test_missing_schema_is_a_configuration_error(database: Database) -> None:
    admin = database.admin_engine()
    try:
        with admin.begin() as connection:
            connection.execute(text(f"alter schema {API_SCHEMA} rename to shopflow_api_moved"))
        engine = database.engine_for("datapulse_simulator")
        with pytest.raises(ConfigurationError, match=r"init\.sql"):
            PostgresPaymentStore(engine).create_tables()
        engine.dispose()
    finally:
        with admin.begin() as connection:
            connection.execute(text(f"alter schema shopflow_api_moved rename to {API_SCHEMA}"))
        admin.dispose()


@pytest.mark.integration
def test_app_from_env_creates_the_table_on_startup(
    database: Database, simulator_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    with simulator_engine.begin() as connection:
        connection.execute(text(f"drop table {API_SCHEMA}.payments"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATAPULSE_DB_SIMULATOR_URL", database.url_for("datapulse_simulator"))

    with TestClient(create_app_from_env()) as client:
        response = client.get("/payments")

    assert response.status_code == 200
    assert response.json() == {"data": [], "next_cursor": None, "has_more": False}


def _walk(client: TestClient, **params: Any) -> list[str]:
    ids: list[str] = []
    cursor = params.pop("cursor", None)
    while True:
        query = {**params, **({"cursor": cursor} if cursor else {})}
        body = client.get("/payments", params=query).json()
        ids += [item["payment_id"] for item in body["data"]]
        cursor = body["next_cursor"]
        if cursor is None:
            return ids
