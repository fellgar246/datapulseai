"""Integration tests: simulated ticks, with faults, published to the real sources."""

import csv
import shutil
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, inspect, text

from datapulse_core.errors import ConfigurationError
from datapulse_core.testing.postgres import Database
from datapulse_simulator.faults import TickBatch
from datapulse_simulator.runner import Simulator, SimulatorSettings, SourcePublisher
from datapulse_simulator.sinks import API_SCHEMA, SOURCE_SCHEMA, PostgresPaymentStore, PostgresSink

pytestmark = pytest.mark.integration

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
START = datetime(2026, 1, 5, tzinfo=UTC)


@pytest.fixture
def engine(database: Database) -> Iterator[Engine]:
    engine = database.engine_for("datapulse_simulator")
    yield engine
    # Restore the original table shapes for the other integration tests.
    PostgresSink(engine).reset()
    PostgresPaymentStore(engine).reset()
    engine.dispose()


@pytest.fixture
def simulator(database: Database, engine: Engine, tmp_path: Path) -> Simulator:
    shutil.copytree(SCENARIOS_DIR, tmp_path / "scenarios")
    settings = SimulatorSettings(
        state_path=tmp_path / "sim.duckdb",
        scenarios_dir=tmp_path / "scenarios",
        start=START,
        customers=50,
        products=12,
        db_url=SecretStr(database.url_for("datapulse_simulator")),
        landing_dir=tmp_path / "landing",
    )
    return Simulator(settings)


def _columns(engine: Engine, table: str) -> dict[str, bool]:
    return {
        c["name"]: c["nullable"] for c in inspect(engine).get_columns(table, schema=SOURCE_SCHEMA)
    }


def _count(engine: Engine, sql: str) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(sql)).scalar_one())


@pytest.mark.integration
def test_a_clean_run_publishes_every_source(simulator: Simulator, engine: Engine) -> None:
    reports = simulator.run(seed=4, ticks=26)

    orders = sum(r.published["orders"] for r in reports)
    assert _count(engine, f"select count(*) from {SOURCE_SCHEMA}.orders") == orders
    assert _count(engine, f"select count(*) from {SOURCE_SCHEMA}.customers") == 50
    assert _count(engine, f"select count(*) from {API_SCHEMA}.payments") == orders
    landing = simulator.settings.landing_dir / "products"
    assert sorted(p.name for p in landing.iterdir()) == ["2026-01-05.csv", "2026-01-06.csv"]
    with (landing / "2026-01-06.csv").open(encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 12


@pytest.mark.integration
def test_schema_drift_adds_the_new_column_and_empties_the_old_one(
    simulator: Simulator, engine: Engine, database: Database
) -> None:
    simulator.run(seed=4, ticks=32, scenario_ids=["schema_drift_amount"])

    columns = _columns(engine, "orders")
    assert "amount_cents" in columns
    assert columns["amount"] is True  # now nullable
    with engine.connect() as connection:
        drifted = connection.execute(
            text(
                f"select amount, amount_cents from {SOURCE_SCHEMA}.orders "
                "where order_id >= 30000000 order by order_id limit 5"
            )
        ).all()
        before = connection.execute(
            text(
                f"select count(*) from {SOURCE_SCHEMA}.orders where order_id < 30000000 "
                "and (amount is null or amount_cents is not null)"
            )
        ).scalar_one()
    assert drifted
    assert all(amount is None and cents > 0 for amount, cents in drifted)
    assert before == 0

    pipeline = database.engine_for("datapulse_pipeline")
    try:
        with pipeline.connect() as connection:
            readable = connection.execute(
                text(f"select count(amount_cents) from {SOURCE_SCHEMA}.orders")
            ).scalar_one()
        assert readable >= len(drifted)
    finally:
        pipeline.dispose()

    simulator.run(seed=4, ticks=1)
    assert "amount_cents" not in _columns(engine, "orders")
    assert _columns(engine, "orders")["amount"] is False


@pytest.mark.integration
def test_null_customer_fk_lands_nulls_in_the_orders_table(
    simulator: Simulator, engine: Engine
) -> None:
    simulator.run(seed=4, ticks=31, scenario_ids=["null_customer_fk"])

    nulls_in_window = _count(
        engine,
        f"select count(*) from {SOURCE_SCHEMA}.orders "
        "where customer_id is null and order_id between 24000000 and 30999999",
    )
    nulls_outside = _count(
        engine,
        f"select count(*) from {SOURCE_SCHEMA}.orders "
        "where customer_id is null and order_id < 24000000",
    )
    assert nulls_in_window > 0
    assert nulls_outside == 0


@pytest.mark.integration
def test_a_retry_rewrites_the_previous_hour_of_orders(simulator: Simulator) -> None:
    reports = simulator.run(seed=4, ticks=22, scenario_ids=["duplicate_batch_retry"])

    assert reports[20].published["orders"] == (
        reports[19].published["orders"] + reports[20].published["payments"]
    )
    assert reports[21].published["orders"] == reports[21].published["payments"]


@pytest.mark.integration
def test_late_payments_reach_the_api_six_ticks_later(simulator: Simulator, engine: Engine) -> None:
    reports = simulator.run(seed=4, ticks=36, scenario_ids=["late_payments"])

    assert [reports[t].published["payments"] for t in range(24, 30)] == [0] * 6
    assert all(
        reports[t + 6].published["payments"]
        == reports[t + 6].published["orders"] + reports[t].published["orders"]
        for t in range(24, 30)
    )
    total_orders = sum(r.published["orders"] for r in reports)
    assert _count(engine, f"select count(*) from {API_SCHEMA}.payments") == total_orders


@pytest.mark.integration
def test_publish_rows_rejects_unknown_datasets_and_missing_keys(engine: Engine) -> None:
    sink = PostgresSink(engine)
    sink.create_tables()

    with pytest.raises(ConfigurationError, match="no 'refunds' table"):
        sink.publish_rows("refunds", [{"id": 1}])
    with pytest.raises(ConfigurationError, match="primary key"):
        sink.publish_rows("orders", [{"customer_id": 1}])
    assert sink.publish_rows("orders", []) == 0


@pytest.mark.integration
def test_reshaped_payments_cannot_be_served(engine: Engine, tmp_path: Path) -> None:
    publisher = SourcePublisher(PostgresSink(engine), PostgresPaymentStore(engine), tmp_path)
    batch = TickBatch(0, START, {"payments": ({"payment_id": "p", "amount_cents": 100},)})

    with pytest.raises(ConfigurationError, match="payment schema"):
        publisher.publish(batch)


@pytest.mark.integration
def test_new_columns_get_a_type_inferred_from_their_values(engine: Engine) -> None:
    sink = PostgresSink(engine)
    sink.reset()
    base = {
        "customer_id": 1,
        "full_name": "A",
        "email": "a@example.com",
        "phone": "1",
        "country": "US",
        "city": "X",
        "created_at": START,
        "updated_at": START,
    }
    extra = {
        "is_vip": True,
        "score": Decimal("1.5"),
        "ratio": 0.25,
        "birthday": date(1990, 1, 1),
        "seen_at": START,
        "note": "hi",
        "empty": None,
    }

    assert sink.publish_rows("customers", [{**base, **extra}]) == 1

    types = {
        c["name"]: type(c["type"]).__name__
        for c in inspect(engine).get_columns("customers", schema=SOURCE_SCHEMA)
    }
    assert {name: types[name] for name in extra} == {
        "is_vip": "BOOLEAN",
        "score": "NUMERIC",
        "ratio": "DOUBLE_PRECISION",
        "birthday": "DATE",
        "seen_at": "TIMESTAMP",
        "note": "TEXT",
        "empty": "TEXT",
    }


@pytest.mark.integration
def test_rows_with_only_the_key_are_inserted_once(engine: Engine) -> None:
    sink = PostgresSink(engine)
    sink.reset()
    with engine.begin() as connection:
        for column in (
            "product_id",
            "quantity",
            "amount",
            "currency",
            "country",
            "channel",
            "status",
            "created_at",
            "updated_at",
        ):
            connection.execute(
                text(f"alter table {SOURCE_SCHEMA}.orders alter column {column} drop not null")
            )

    assert sink.publish_rows("orders", [{"order_id": 1}, {"order_id": 2}]) == 2
    assert sink.publish_rows("orders", [{"order_id": 1}]) == 0
