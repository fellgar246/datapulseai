"""Tests for the simulated payments API, served from an in-memory store."""

import base64
import json
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from datapulse_core.errors import ConfigurationError
from datapulse_simulator.clock import TICK
from datapulse_simulator.entities import Payment
from datapulse_simulator.generators import (
    generate_customers,
    generate_orders,
    generate_payments,
    generate_products,
)
from datapulse_simulator.sinks import ChaosConfig, InMemoryPaymentStore, PaymentStore, create_app
from datapulse_simulator.sinks.payments_api import (
    MAX_LIMIT,
    PageKey,
    PaymentsApiSettings,
    create_app_from_env,
    decode_cursor,
    encode_cursor,
)

START = datetime(2026, 1, 5, tzinfo=UTC)
SEED = 7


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


@pytest.fixture(scope="module")
def payments() -> list[Payment]:
    return _payments(range(18, 22))


@pytest.fixture
def store(payments: list[Payment]) -> InMemoryPaymentStore:
    return InMemoryPaymentStore(payments)


@pytest.fixture
def client(store: InMemoryPaymentStore) -> Iterator[TestClient]:
    with TestClient(create_app(store)) as client:
        yield client


def _walk(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    """Follow `next_cursor` until the last page and return every item."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        query = {**params, **({"cursor": cursor} if cursor else {})}
        response = client.get("/payments", params=query)
        assert response.status_code == 200, response.text
        body = response.json()
        items += body["data"]
        assert body["has_more"] == (body["next_cursor"] is not None)
        if not body["has_more"]:
            return items
        cursor = body["next_cursor"]


def _ids(items: list[dict[str, Any]]) -> list[str]:
    return [item["payment_id"] for item in items]


def _ordered(payments: list[Payment]) -> list[Payment]:
    return sorted(payments, key=lambda p: (p.updated_at, p.payment_id))


@pytest.mark.unit
def test_paging_returns_every_payment_once_in_order(
    client: TestClient, payments: list[Payment]
) -> None:
    items = _walk(client, limit=37)

    assert len(payments) > 37 * 3
    assert _ids(items) == [p.payment_id for p in _ordered(payments)]


@pytest.mark.unit
def test_payments_are_serialized_with_decimal_amounts_and_utc_timestamps(
    client: TestClient, payments: list[Payment]
) -> None:
    first = _ordered(payments)[0]

    [item] = client.get("/payments", params={"limit": 1}).json()["data"]

    assert item == {
        "payment_id": first.payment_id,
        "order_id": first.order_id,
        "amount": str(first.amount),
        "currency": "USD",
        "method": first.method,
        "status": first.status,
        "created_at": first.created_at.isoformat().replace("+00:00", "Z"),
        "updated_at": first.updated_at.isoformat().replace("+00:00", "Z"),
    }


@pytest.mark.unit
def test_default_page_size_is_one_hundred(client: TestClient) -> None:
    body = client.get("/payments").json()

    assert len(body["data"]) == 100
    assert body["has_more"] is True


@pytest.mark.unit
def test_since_keeps_payments_updated_strictly_after_it(
    client: TestClient, payments: list[Payment]
) -> None:
    boundary = _ordered(payments)[50].updated_at

    items = _walk(client, since=boundary.isoformat(), limit=40)

    expected = [p.payment_id for p in _ordered(payments) if p.updated_at > boundary]
    assert _ids(items) == expected
    assert expected


@pytest.mark.unit
def test_since_accepts_other_offsets(client: TestClient, payments: list[Payment]) -> None:
    boundary = _ordered(payments)[10].updated_at
    in_mexico = boundary.astimezone(timezone(timedelta(hours=-6)))

    assert _walk(client, since=in_mexico.isoformat()) == _walk(client, since=boundary.isoformat())


@pytest.mark.unit
def test_pages_stay_consistent_while_new_payments_are_published(
    client: TestClient, store: InMemoryPaymentStore, payments: list[Payment]
) -> None:
    first = client.get("/payments", params={"limit": 25}).json()
    later = _payments(range(22, 23))
    store.publish(later)

    rest = _walk(client, limit=25, cursor=first["next_cursor"])

    seen = _ids(first["data"]) + _ids(rest)
    assert seen == [p.payment_id for p in _ordered(payments + later)]


@pytest.mark.unit
def test_an_updated_payment_moves_to_the_end(
    client: TestClient, store: InMemoryPaymentStore, payments: list[Payment]
) -> None:
    first = _ordered(payments)[0]
    watermark = _ordered(payments)[-1].updated_at
    store.publish([replace(first, status="failed", updated_at=watermark + timedelta(hours=1))])

    items = _walk(client, since=watermark.isoformat())

    assert [(i["payment_id"], i["status"]) for i in items] == [(first.payment_id, "failed")]


@pytest.mark.unit
def test_empty_store_returns_an_empty_last_page() -> None:
    with TestClient(create_app(InMemoryPaymentStore())) as client:
        body = client.get("/payments").json()

    assert body == {"data": [], "next_cursor": None, "has_more": False}


@pytest.mark.unit
@pytest.mark.parametrize("limit", [0, MAX_LIMIT + 1, -5])
def test_limit_out_of_range_is_rejected(client: TestClient, limit: int) -> None:
    response = client.get("/payments", params={"limit": limit})

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["errors"][0]["loc"] == ["query", "limit"]


@pytest.mark.unit
def test_maximum_limit_is_accepted(client: TestClient) -> None:
    assert client.get("/payments", params={"limit": MAX_LIMIT}).status_code == 200


@pytest.mark.unit
@pytest.mark.parametrize("cursor", ["garbage", "e30", encode_cursor(PageKey(START, "x"))[:-3]])
def test_invalid_cursor_is_a_bad_request(client: TestClient, cursor: str) -> None:
    response = client.get("/payments", params={"cursor": cursor})

    assert response.status_code == 400
    assert response.json() == {
        "type": "about:blank",
        "title": "Bad Request",
        "status": 400,
        "detail": "cursor is not valid.",
        "instance": "/payments",
    }


@pytest.mark.unit
def test_naive_since_is_a_bad_request(client: TestClient) -> None:
    response = client.get("/payments", params={"since": "2026-01-05T10:00:00"})

    assert response.status_code == 400
    assert "offset" in response.json()["detail"]


@pytest.mark.unit
def test_cursor_round_trip() -> None:
    key = PageKey(datetime(2026, 1, 5, 10, 30, tzinfo=UTC), "pay_00ff")

    assert decode_cursor(encode_cursor(key)) == key


@pytest.mark.unit
@pytest.mark.parametrize(
    "payload",
    [
        {"updated_at": "2026-01-05T10:00:00", "payment_id": "p"},
        {"updated_at": "2026-01-05T10:00:00Z", "payment_id": 3},
        {"updated_at": "2026-01-05T10:00:00Z"},
        ["not", "an", "object"],
    ],
)
def test_decode_cursor_rejects_malformed_payloads(payload: object) -> None:
    cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    with pytest.raises(ValueError, match="invalid pagination cursor"):
        decode_cursor(cursor)


@pytest.mark.unit
def test_in_memory_store_reset_removes_everything(payments: list[Payment]) -> None:
    store = InMemoryPaymentStore(payments)

    store.reset()

    assert store.page(since=None, after=None, limit=10) == []


@pytest.mark.unit
def test_in_memory_store_counts_only_new_or_changed_payments(payments: list[Payment]) -> None:
    store = InMemoryPaymentStore()

    assert isinstance(store, PaymentStore)
    assert store.publish(payments) == len(payments)
    assert store.publish(payments) == 0
    assert store.publish([replace(payments[0], amount=Decimal("1.00")), payments[1]]) == 1


# --- Chaos -------------------------------------------------------------------


class _Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.mark.unit
def test_latency_is_waited_out_before_each_request(store: InMemoryPaymentStore) -> None:
    sleeps = _Sleeps()
    app = create_app(store, chaos=ChaosConfig(latency=0.25, jitter=0.5, seed=1), sleep=sleeps)

    with TestClient(app) as client:
        for _ in range(20):
            assert client.get("/payments", params={"limit": 1}).status_code == 200
        assert client.get("/health").status_code == 200

    assert len(sleeps.calls) == 20
    assert all(0.25 <= s <= 0.75 for s in sleeps.calls)
    assert len(set(sleeps.calls)) > 1


@pytest.mark.unit
def test_no_chaos_means_no_waiting(store: InMemoryPaymentStore) -> None:
    sleeps = _Sleeps()

    with TestClient(create_app(store, sleep=sleeps)) as client:
        client.get("/payments")

    assert sleeps.calls == []


@pytest.mark.unit
def test_real_latency_slows_responses(store: InMemoryPaymentStore) -> None:
    with TestClient(create_app(store, chaos=ChaosConfig(latency=0.05))) as client:
        started = time.perf_counter()
        client.get("/payments", params={"limit": 1})

    assert time.perf_counter() - started >= 0.05


@pytest.mark.unit
@pytest.mark.parametrize("status", [500, 502, 503])
def test_every_request_fails_at_error_rate_one(store: InMemoryPaymentStore, status: int) -> None:
    app = create_app(store, chaos=ChaosConfig(error_rate=1.0, error_status=status))

    with TestClient(app) as client:
        response = client.get("/payments")
        health = client.get("/health")

    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["detail"] == "Simulated upstream failure; retry later."
    assert health.json() == {"status": "ok"}


@pytest.mark.unit
def test_error_rate_fails_about_that_share_and_is_reproducible(
    store: InMemoryPaymentStore,
) -> None:
    def statuses(seed: int) -> list[int]:
        app = create_app(store, chaos=ChaosConfig(error_rate=0.3, seed=seed))
        with TestClient(app) as client:
            return [client.get("/payments", params={"limit": 1}).status_code for _ in range(300)]

    first = statuses(5)

    assert set(first) == {200, 503}
    assert 60 <= first.count(503) <= 120
    assert statuses(5) == first
    assert statuses(6) != first


@pytest.mark.unit
def test_paging_through_failures_with_retries_still_gets_everything(
    store: InMemoryPaymentStore, payments: list[Payment]
) -> None:
    app = create_app(store, chaos=ChaosConfig(error_rate=0.4, seed=3))
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    failures = 0
    with TestClient(app) as client:
        while True:
            params = {"limit": 50, **({"cursor": cursor} if cursor else {})}
            response = client.get("/payments", params=params)
            if response.status_code == 503:
                failures += 1
                continue
            body = response.json()
            items += body["data"]
            cursor = body["next_cursor"]
            if cursor is None:
                break

    assert failures > 0
    assert _ids(items) == [p.payment_id for p in _ordered(payments)]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("config", "problem"),
    [
        ({"latency": -1}, "latency"),
        ({"jitter": float("nan")}, "jitter"),
        ({"latency": float("inf")}, "latency"),
        ({"error_rate": 1.5}, "error_rate"),
        ({"error_rate": float("nan")}, "error_rate"),
        ({"error_status": 404}, "error_status"),
        ({"error_status": 600}, "error_status"),
    ],
)
def test_invalid_chaos_is_rejected(config: dict[str, Any], problem: str) -> None:
    with pytest.raises(ConfigurationError, match=problem) as raised:
        ChaosConfig(**config)

    problems = raised.value.context["problems"]
    assert isinstance(problems, list)
    assert len(problems) == 1  # pyright: ignore[reportUnknownArgumentType]


# --- Settings ----------------------------------------------------------------

DB_URL = "postgresql+psycopg://datapulse_simulator:secret@localhost:5432/datapulse"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    monkeypatch.chdir(tmp_path)  # no .env file
    for name in (
        "DATAPULSE_DB_SIMULATOR_URL",
        "DATAPULSE_SIM_API_LATENCY_MS",
        "DATAPULSE_SIM_API_JITTER_MS",
        "DATAPULSE_SIM_API_ERROR_RATE",
        "DATAPULSE_SIM_API_ERROR_STATUS",
        "DATAPULSE_SIM_API_SEED",
    ):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.unit
def test_settings_map_to_chaos(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATAPULSE_DB_SIMULATOR_URL", DB_URL)
    clean_env.setenv("DATAPULSE_SIM_API_LATENCY_MS", "150")
    clean_env.setenv("DATAPULSE_SIM_API_JITTER_MS", "50")
    clean_env.setenv("DATAPULSE_SIM_API_ERROR_RATE", "0.1")
    clean_env.setenv("DATAPULSE_SIM_API_ERROR_STATUS", "502")
    clean_env.setenv("DATAPULSE_SIM_API_SEED", "9")

    settings = PaymentsApiSettings()  # pyright: ignore[reportCallIssue]

    assert settings.db_url.get_secret_value() == DB_URL
    assert settings.chaos() == ChaosConfig(
        latency=0.15, jitter=0.05, error_rate=0.1, error_status=502, seed=9
    )


@pytest.mark.unit
def test_settings_default_to_no_chaos(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATAPULSE_DB_SIMULATOR_URL", DB_URL)
    clean_env.setenv("DATAPULSE_SIM_API_SEED", "")

    assert PaymentsApiSettings().chaos() == ChaosConfig()  # pyright: ignore[reportCallIssue]


@pytest.mark.unit
def test_app_from_env_builds_without_connecting(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATAPULSE_DB_SIMULATOR_URL", DB_URL)

    app = create_app_from_env()

    assert {"/payments", "/health"} <= {getattr(r, "path", "") for r in app.routes}


@pytest.mark.unit
def test_app_from_env_names_missing_and_invalid_variables(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATAPULSE_SIM_API_ERROR_RATE", "2")
    clean_env.setenv("DATAPULSE_SIM_API_ERROR_STATUS", "418")

    with pytest.raises(ConfigurationError) as raised:
        create_app_from_env()

    assert raised.value.context["invalid"] == [
        "DATAPULSE_DB_SIMULATOR_URL",
        "DATAPULSE_SIM_API_ERROR_RATE",
        "DATAPULSE_SIM_API_ERROR_STATUS",
    ]
    assert "418" not in raised.value.message
