"""Tests for the `datapulse sim` command line."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datapulse_simulator.cli import app, main
from datapulse_simulator.runner import InMemoryPublisher, Simulator, SimulatorSettings

SCENARIOS_DIR = Path(__file__).resolve().parents[4] / "evals" / "scenarios"


@pytest.fixture
def simulator(tmp_path: Path) -> Simulator:
    shutil.copytree(SCENARIOS_DIR, tmp_path / "scenarios")
    settings = SimulatorSettings(
        state_path=tmp_path / "sim.duckdb",
        scenarios_dir=tmp_path / "scenarios",
        start=datetime(2026, 1, 5, tzinfo=UTC),
        customers=40,
        products=10,
    )
    return Simulator(settings, publisher=InMemoryPublisher())


def _invoke(simulator: Simulator, *args: str) -> tuple[int, str, str]:
    result = CliRunner().invoke(app, ["sim", *args], obj=simulator)
    return result.exit_code, result.stdout, result.stderr


@pytest.mark.unit
def test_run_prints_each_tick_and_its_faults(simulator: Simulator) -> None:
    code, out, _ = _invoke(
        simulator, "run", "--scenario", "duplicate_batch_retry", "--seed", "3", "--ticks", "22"
    )

    assert code == 0
    lines = out.splitlines()
    assert lines[0].startswith("tick    0  2026-01-05 00:00Z  customers 40, products 10, orders ")
    assert "faults: duplicate_batch_retry" in lines[20]
    assert "faults" not in lines[19] + lines[21]
    assert lines[-1] == "simulated 22 tick(s); next tick is 22"


@pytest.mark.unit
def test_tick_continues_the_simulation(simulator: Simulator) -> None:
    _invoke(simulator, "run", "--seed", "3", "--ticks", "2")

    code, out, _ = _invoke(simulator, "tick", "-n", "3")

    assert code == 0
    assert [line.split()[1] for line in out.splitlines()[:3]] == ["2", "3", "4"]


@pytest.mark.unit
def test_activate_deactivate_and_list(simulator: Simulator) -> None:
    code, out, _ = _invoke(simulator, "activate", "late_payments", "--start", "0", "--end", "3")
    assert (code, out) == (0, "activated late_payments from tick 0 to tick 3\n")
    _, out, _ = _invoke(simulator, "activate", "null_customer_fk")
    assert out == "activated null_customer_fk from tick 24 to tick 30\n"

    code, listing, _ = _invoke(simulator, "list")

    assert code == 0
    lines = listing.splitlines()
    assert lines[0] == "no simulation yet; start one with `datapulse sim run`"
    assert lines[1].split() == ["SCENARIO", "STATE", "TARGET", "MUTATION", "WINDOW"]
    rows = {line.split()[0]: line.split()[1:] for line in lines[2:]}
    assert rows["late_payments"] == ["active", "source.payments", "delay_source", "0-3"]
    assert rows["null_customer_fk"] == ["scheduled", "source.orders", "null_out", "24-30"]
    assert rows["schema_drift_amount"] == [
        "inactive",
        "source.orders",
        "rename_column",
        "default",
        "30-",
    ]

    code, out, _ = _invoke(simulator, "deactivate", "late_payments", "--at", "2")
    assert (code, out) == (0, "deactivated late_payments\n")
    _invoke(simulator, "tick", "-n", "2")
    _, listing, _ = _invoke(simulator, "list")
    assert listing.splitlines()[0] == "seed 42, next tick 2"
    assert "0-1" in next(line for line in listing.splitlines() if line.startswith("late_payments"))


@pytest.mark.unit
def test_open_windows_are_shown_without_an_end(simulator: Simulator) -> None:
    _invoke(simulator, "activate", "schema_drift_amount", "--start", "5")

    _, listing, _ = _invoke(simulator, "list")

    assert "5-" in next(line for line in listing.splitlines() if line.startswith("schema_drift"))
    code, out, _ = _invoke(simulator, "activate", "duplicate_batch_retry", "--start", "1")
    assert out == "activated duplicate_batch_retry from tick 1 until deactivated\n"
    assert code == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("activate", "nope"), "error: no scenario 'nope'"),
        (("deactivate", "late_payments"), "error: scenario 'late_payments' is not active"),
        (("run", "--seed", "1", "--ticks", "1", "-s", "nope"), "error: no scenario 'nope'"),
    ],
)
def test_expected_errors_exit_with_status_one(
    simulator: Simulator, args: tuple[str, ...], message: str
) -> None:
    code, _, err = _invoke(simulator, *args)

    assert code == 1
    assert err.startswith(message)


@pytest.mark.unit
def test_invalid_options_are_usage_errors(simulator: Simulator) -> None:
    code, _, _ = _invoke(simulator, "tick", "--count", "0")

    assert code == 2


@pytest.mark.unit
def test_without_an_injected_simulator_settings_are_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    shutil.copytree(SCENARIOS_DIR, tmp_path / "evals" / "scenarios")

    result = CliRunner().invoke(app, ["sim", "list"])

    assert result.exit_code == 0
    assert "null_customer_fk" in result.stdout
    assert not (tmp_path / "data" / "sim.duckdb").exists()  # listing is read-only


@pytest.mark.unit
def test_main_runs_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["datapulse", "--help"])

    with pytest.raises(SystemExit) as exited:
        main()

    assert exited.value.code == 0
