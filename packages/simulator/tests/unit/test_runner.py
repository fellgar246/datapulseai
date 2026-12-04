"""Tests for the tick loop and simulator control, with an in-memory publisher."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from datapulse_core.errors import ConfigurationError, ConflictError, NotFoundError
from datapulse_simulator.clock import TICK
from datapulse_simulator.faults import Activation, DuckDBFaultLog, load_scenario
from datapulse_simulator.faults.activations import DuckDBActivationStore
from datapulse_simulator.runner import (
    InMemoryPublisher,
    Publisher,
    Simulator,
    SimulatorSettings,
    SourcePublisher,
    TickGenerator,
)

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
START = datetime(2026, 1, 5, tzinfo=UTC)


@pytest.fixture
def settings(tmp_path: Path) -> SimulatorSettings:
    scenarios = tmp_path / "scenarios"
    shutil.copytree(SCENARIOS_DIR, scenarios)
    return SimulatorSettings(
        state_path=tmp_path / "sim.duckdb",
        scenarios_dir=scenarios,
        seed=7,
        start=START,
        customers=60,
        products=15,
    )


@pytest.fixture
def publisher() -> InMemoryPublisher:
    return InMemoryPublisher()


@pytest.fixture
def simulator(settings: SimulatorSettings, publisher: InMemoryPublisher) -> Simulator:
    return Simulator(settings, publisher=publisher)


@pytest.mark.unit
def test_tick_starts_a_simulation_and_later_commands_continue_it(
    settings: SimulatorSettings, publisher: InMemoryPublisher
) -> None:
    first = Simulator(settings, publisher=publisher).tick(3)
    second = Simulator(settings, publisher=publisher).tick(2)

    assert [r.tick for r in first + second] == [0, 1, 2, 3, 4]
    assert [r.tick_start for r in second] == [START + 3 * TICK, START + 4 * TICK]
    status = Simulator(settings, publisher=publisher).status()
    assert status.clock is not None
    assert (status.clock.seed, status.clock.current_tick) == (7, 5)


@pytest.mark.unit
def test_catalogs_are_published_at_tick_zero_and_each_midnight(
    simulator: Simulator, publisher: InMemoryPublisher
) -> None:
    reports = simulator.tick(26)

    catalog_ticks = [b.tick for b in publisher.batches if "customers" in b.datasets]
    assert catalog_ticks == [0, 24]
    assert reports[0].published["customers"] == 60
    assert reports[0].published["products"] == 15
    assert set(reports[1].published) == {"orders", "payments"}
    assert all(r.published["orders"] == r.published["payments"] for r in reports)


@pytest.mark.unit
def test_tick_generator_is_deterministic() -> None:
    def make() -> TickGenerator:
        return TickGenerator(seed=3, start=START, customers=20, products=5)

    assert make().batch_at(9) == make().batch_at(9)
    assert make().batch_at(9) != make().batch_at(10)


@pytest.mark.unit
def test_run_starts_over_with_the_seed_and_the_scenarios(
    settings: SimulatorSettings, publisher: InMemoryPublisher
) -> None:
    simulator = Simulator(settings, publisher=publisher)
    simulator.tick(5)
    simulator.activate("schema_drift_amount")

    reports = simulator.run(seed=11, ticks=32, scenario_ids=["null_customer_fk"])

    assert [r.tick for r in reports] == list(range(32))
    assert len(publisher.batches) == 32  # the earlier ticks were reset away
    faulty = [r.tick for r in reports if r.faults]
    assert faulty == list(range(24, 31))
    assert all(r.faults == ("null_customer_fk",) for r in reports if r.faults)
    nulls = [sum(row["customer_id"] is None for row in b.rows("orders")) for b in publisher.batches]
    assert all(n > 0 for n in nulls[24:31])
    assert not any(nulls[:24] + nulls[31:])
    log = DuckDBFaultLog(settings.state_path).records()
    assert [(r.seed, r.tick) for r in log] == [(11, t) for t in range(24, 31)]
    status = simulator.status()
    assert status.clock is not None
    assert (status.clock.seed, status.clock.current_tick) == (11, 32)
    assert {s.scenario.id: s.state for s in status.scenarios}["schema_drift_amount"] == "inactive"


@pytest.mark.unit
def test_rerunning_a_seed_replaces_its_fault_log_only(
    settings: SimulatorSettings, simulator: Simulator
) -> None:
    simulator.run(seed=1, ticks=26, scenario_ids=["null_customer_fk"])
    simulator.run(seed=2, ticks=25, scenario_ids=["null_customer_fk"])
    simulator.run(seed=1, ticks=25, scenario_ids=["null_customer_fk"])

    log = DuckDBFaultLog(settings.state_path).records()
    assert sorted((r.seed, r.tick) for r in log) == [(1, 24), (2, 24)]


@pytest.mark.unit
def test_run_with_an_unknown_scenario_changes_nothing(
    simulator: Simulator, publisher: InMemoryPublisher
) -> None:
    simulator.tick(2)

    with pytest.raises(NotFoundError, match="no scenario 'nope'"):
        simulator.run(seed=5, ticks=3, scenario_ids=["nope"])

    status = simulator.status()
    assert status.clock is not None
    assert (status.clock.seed, status.clock.current_tick) == (7, 2)
    assert len(publisher.batches) == 2


@pytest.mark.unit
def test_activations_persist_and_drive_the_state(
    settings: SimulatorSettings, publisher: InMemoryPublisher
) -> None:
    Simulator(settings, publisher=publisher).activate("late_payments", start_tick=2, end_tick=3)
    Simulator(settings, publisher=publisher).activate("null_customer_fk", start_tick=0)

    def states() -> dict[str, str]:
        status = Simulator(settings, publisher=publisher).status()
        return {s.scenario.id: s.state for s in status.scenarios}

    assert states() == {
        "currency_mxn_shift": "inactive",
        "duplicate_batch_retry": "inactive",
        "late_payments": "scheduled",
        "missing_country_partition": "inactive",
        "null_customer_fk": "active",
        "revenue_join_fanout": "inactive",
        "schema_drift_amount": "inactive",
    }
    reports = Simulator(settings, publisher=publisher).tick(3)
    assert [r.faults for r in reports] == [
        ("null_customer_fk",),
        ("null_customer_fk",),
        ("null_customer_fk", "late_payments"),
    ]
    Simulator(settings, publisher=publisher).deactivate("null_customer_fk")
    Simulator(settings, publisher=publisher).tick(8)
    assert states()["null_customer_fk"] == "ended"
    assert states()["late_payments"] == "ended"


@pytest.mark.unit
def test_activation_errors_surface(simulator: Simulator) -> None:
    simulator.activate("null_customer_fk")

    with pytest.raises(ConflictError):
        simulator.activate("null_customer_fk")
    with pytest.raises(NotFoundError):
        simulator.activate("unknown")
    with pytest.raises(NotFoundError):
        simulator.deactivate("unknown")
    with pytest.raises(NotFoundError, match="not active"):
        simulator.deactivate("late_payments")


@pytest.mark.unit
def test_deactivate_defaults_to_the_next_tick(simulator: Simulator) -> None:
    simulator.activate("null_customer_fk", start_tick=0)
    simulator.tick(4)

    simulator.deactivate("null_customer_fk")

    [item] = [s for s in simulator.status().scenarios if s.scenario.id == "null_customer_fk"]
    assert [(a.start_tick, a.end_tick) for a in item.activations] == [(0, 3)]


@pytest.mark.unit
def test_a_deleted_scenario_file_is_reported(
    settings: SimulatorSettings, simulator: Simulator
) -> None:
    simulator.activate("late_payments")
    (settings.scenarios_dir / "late_payments.yaml").unlink()

    with pytest.raises(ConfigurationError, match="late_payments"):
        simulator.status()


@pytest.mark.unit
def test_activation_store_round_trip(tmp_path: Path) -> None:
    scenario = load_scenario(SCENARIOS_DIR / "late_payments.yaml")
    store = DuckDBActivationStore(tmp_path / "sim.duckdb")

    assert store.load({}) == []
    store.save([Activation(scenario, 3, None), Activation(scenario, 0, 1)])
    assert store.load({scenario.id: scenario}) == [
        Activation(scenario, 0, 1),
        Activation(scenario, 3, None),
    ]
    store.save([])
    assert store.load({scenario.id: scenario}) == []


@pytest.mark.unit
def test_publishing_needs_the_simulator_database_url(tmp_path: Path) -> None:
    settings = SimulatorSettings(state_path=tmp_path / "sim.duckdb", db_url=None)

    with pytest.raises(ConfigurationError, match="DATAPULSE_DB_SIMULATOR_URL"):
        _ = Simulator(settings).publisher
    with pytest.raises(ConfigurationError):
        SourcePublisher.from_settings(settings)


@pytest.mark.unit
def test_publishers_satisfy_the_protocol() -> None:
    assert isinstance(InMemoryPublisher(), Publisher)


@pytest.mark.unit
def test_settings_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DATAPULSE_SIM_STATE_PATH", "state/sim.duckdb")
    monkeypatch.setenv("DATAPULSE_SIM_SEED", "9")
    monkeypatch.setenv("DATAPULSE_SIM_START", "2026-03-02T00:00:00Z")
    monkeypatch.setenv("DATAPULSE_SIM_CUSTOMERS", "10")
    monkeypatch.setenv("DATAPULSE_DB_SIMULATOR_URL", "postgresql+psycopg://s:p@h/d")
    monkeypatch.setenv("DATAPULSE_LANDING_DIR", "drop")

    settings = SimulatorSettings()

    assert settings.state_path == Path("state/sim.duckdb")
    assert (settings.seed, settings.customers, settings.products) == (9, 10, 300)
    assert settings.start == datetime(2026, 3, 2, tzinfo=UTC)
    assert settings.db_url is not None
    assert settings.landing_dir == Path("drop")
    assert settings.scenarios_dir == Path("evals/scenarios")
