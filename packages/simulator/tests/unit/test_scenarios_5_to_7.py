import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from datapulse_simulator.faults import (
    DEFAULT_MUTATIONS,
    DuckDBFaultLog,
    FaultEngine,
    InMemoryFaultLog,
)
from datapulse_simulator.faults.models import fault_project
from datapulse_simulator.faults.schema import load_scenario
from datapulse_simulator.runner import (
    InMemoryPublisher,
    Simulator,
    SimulatorSettings,
    TickGenerator,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
SCENARIOS = ROOT / "evals" / "scenarios"
DBT = ROOT / "pipelines" / "dbt_shopflow"
MODEL = Path("models/marts/daily_revenue.sql")
SEED = 42


def test_mxn_shift_changes_only_mexican_order_amounts() -> None:
    scenario = load_scenario(SCENARIOS / "currency_mxn_shift.yaml")
    generator = TickGenerator(
        seed=SEED, start=datetime(2026, 1, 5, tzinfo=UTC), customers=200, products=30
    )
    log = InMemoryFaultLog()
    engine = FaultEngine(seed=SEED, log=log, mutations=DEFAULT_MUTATIONS)
    engine.activate(scenario)
    assert scenario.end_tick is not None
    changed = 0
    for tick in range(scenario.start_tick - 1, scenario.end_tick + 2):
        base = generator.batch_at(tick)
        actual = engine.apply(base)
        for original, order in zip(base.rows("orders"), actual.rows("orders"), strict=True):
            targeted = (
                scenario.start_tick <= tick <= scenario.end_tick and original["country"] == "MX"
            )
            expected = (
                {**original, "amount": original["amount"] * Decimal("17.35")}
                if targeted
                else original
            )
            assert order == expected
            changed += int(targeted)
        assert actual.rows("payments") == base.rows("payments")
    assert changed > 0
    assert sum(record.rows_affected for record in log.records()) == changed


def test_missing_partition_drops_only_brazilian_orders_and_their_payments() -> None:
    scenario = load_scenario(SCENARIOS / "missing_country_partition.yaml")
    generator = TickGenerator(
        seed=SEED, start=datetime(2026, 1, 5, tzinfo=UTC), customers=200, products=30
    )
    log = InMemoryFaultLog()
    engine = FaultEngine(seed=SEED, log=log, mutations=DEFAULT_MUTATIONS)
    engine.activate(scenario)
    assert scenario.end_tick is not None
    dropped = 0
    for tick in range(scenario.start_tick - 1, scenario.end_tick + 2):
        base = generator.batch_at(tick)
        actual = engine.apply(base)
        if scenario.start_tick <= tick <= scenario.end_tick:
            kept = tuple(row for row in base.rows("orders") if row["country"] != "BR")
            assert actual.rows("orders") == kept
            ids = {row["order_id"] for row in kept}
            assert actual.rows("payments") == tuple(
                row for row in base.rows("payments") if row["order_id"] in ids
            )
            dropped += len(base.rows("orders")) - len(kept)
        else:
            assert actual == base
    assert dropped > 0
    assert sum(record.rows_affected for record in log.records()) == dropped


def test_model_fault_commits_fanout_and_reverts_on_deactivation(tmp_path: Path) -> None:
    state = tmp_path / "sim.duckdb"
    settings = SimulatorSettings(
        state_path=state, scenarios_dir=SCENARIOS, dbt_project_dir=DBT, customers=15, products=5
    )
    publisher = InMemoryPublisher()
    baseline = (DBT / MODEL).read_text()
    simulator = Simulator(settings, publisher=publisher)
    simulator.activate("revenue_join_fanout", start_tick=0)
    assert fault_project(state, None) is None
    first, second = simulator.tick(2)
    [commit1, commit2] = DuckDBFaultLog(state).records(scenario_id="revenue_join_fanout")
    assert first.faults == second.faults == ("revenue_join_fanout",)
    assert commit1.details["commit"] == commit2.details["commit"]

    repo = Path(commit1.details["repository"])
    branch = subprocess.check_output(
        ["git", "-C", str(repo), "branch", "--show-current"], text=True
    )
    assert branch.strip() == "fault/revenue_join_fanout"
    snapshot = fault_project(state, 0)
    assert snapshot is not None
    faulty_sql = (snapshot / MODEL).read_text()
    assert "orders.order_id = payments.order_id" not in faulty_sql
    assert "cast(payments.created_at at time zone 'UTC' as date)" in faulty_sql
    assert (DBT / MODEL).read_text() == baseline

    # The API and CLI share the same workspace even when invoked in another process.
    Simulator(settings, publisher=publisher).deactivate("revenue_join_fanout")
    assert fault_project(state, None) is None
    assert fault_project(state, 1) == snapshot
    assert (repo / MODEL).read_text() == baseline
    revert = subprocess.check_output(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"], text=True
    )
    assert revert.startswith("Revert")
    assert simulator.tick()[0].faults == ()
    assert fault_project(state, 2) is None

    simulator.activate("revenue_join_fanout", start_tick=3, end_tick=3)
    assert simulator.tick()[0].faults == ("revenue_join_fanout",)
    assert fault_project(state, None) is None
    assert fault_project(state, 3) is not None
