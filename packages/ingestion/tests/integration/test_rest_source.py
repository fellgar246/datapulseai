"""Integration test: `RestSource` reads every payment the simulator stored in Postgres."""

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr
from sqlalchemy import Engine

from datapulse_core.testing.postgres import Database
from datapulse_ingestion.sources import RestSource
from datapulse_simulator.runner import Simulator, SimulatorSettings
from datapulse_simulator.sinks import ChaosConfig, PostgresPaymentStore, PostgresSink, create_app

pytestmark = pytest.mark.integration

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
START = datetime(2026, 1, 5, tzinfo=UTC)


class PaymentRecord(BaseModel):
    payment_id: str


@pytest.fixture
def owner(database: Database) -> Iterator[Engine]:
    engine = database.engine_for("datapulse_simulator")
    yield engine
    PostgresSink(engine).reset()
    PostgresPaymentStore(engine).reset()
    engine.dispose()


async def _no_latency(_: float) -> None:
    return None


@pytest.mark.integration
def test_every_simulated_payment_is_extracted_through_the_api(
    database: Database, owner: Engine, tmp_path: Path
) -> None:
    shutil.copytree(SCENARIOS_DIR, tmp_path / "scenarios")
    simulator = Simulator(
        SimulatorSettings(
            state_path=tmp_path / "sim.duckdb",
            scenarios_dir=tmp_path / "scenarios",
            start=START,
            customers=40,
            products=10,
            db_url=SecretStr(database.url_for("datapulse_simulator")),
            landing_dir=tmp_path / "landing",
        )
    )
    reports = simulator.run(seed=4, ticks=30, scenario_ids=["late_payments"])
    published = sum(r.published["payments"] for r in reports)
    store = PostgresPaymentStore(owner)
    chaos = ChaosConfig(error_rate=0.25, seed=3)
    waits: list[float] = []

    with TestClient(create_app(store, chaos=chaos, sleep=_no_latency)) as api:
        source = RestSource(api, contract=PaymentRecord, page_size=40, sleep=waits.append)
        extracted = [r["payment_id"] for b in source.extract(None, "run-1") for r in b.records]

    assert len(extracted) == published
    assert len(set(extracted)) == published
    assert waits
