"""Tests for the fault log implementations."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from datapulse_simulator.clock import DuckDBClockStore, SimulationClock
from datapulse_simulator.faults import DuckDBFaultLog, FaultLog, FaultRecord, InMemoryFaultLog

START = datetime(2026, 1, 5, tzinfo=UTC)

RECORD = FaultRecord(
    seed=42,
    scenario_id="late_payments",
    tick=12,
    tick_start=START + timedelta(hours=12),
    mutation="delay_source",
    target="source.payments",
    root_node="source.payments",
    category="late_data",
    affected=("raw.payments", "staging.stg_payments"),
    rows_affected=37,
    details={"held_back_ticks": [6, 7], "note": "upstream job late"},
)

type LogFactory = Callable[[Path], FaultLog]

FACTORIES: list[LogFactory] = [
    lambda _: InMemoryFaultLog(),
    lambda tmp_path: DuckDBFaultLog(tmp_path / "sim.duckdb"),
]


@pytest.fixture(params=FACTORIES, ids=["memory", "duckdb"])
def log(request: pytest.FixtureRequest, tmp_path: Path) -> FaultLog:
    factory: LogFactory = request.param
    return factory(tmp_path)


@pytest.mark.unit
def test_implementations_satisfy_the_protocol(log: FaultLog) -> None:
    assert isinstance(log, FaultLog)


@pytest.mark.unit
def test_a_record_reads_back_unchanged(log: FaultLog) -> None:
    log.record(RECORD)

    assert log.records() == [RECORD]


@pytest.mark.unit
def test_the_same_seed_scenario_and_tick_is_replaced(log: FaultLog) -> None:
    log.record(RECORD)
    log.record(replace(RECORD, rows_affected=40))

    assert log.records() == [replace(RECORD, rows_affected=40)]


@pytest.mark.unit
def test_records_are_ordered_by_tick_and_filterable(log: FaultLog) -> None:
    other = replace(RECORD, scenario_id="null_customer_fk", mutation="null_out", tick=11)
    later = replace(RECORD, tick=13)
    another_seed = replace(RECORD, seed=7)
    for entry in (later, RECORD, other, another_seed):
        log.record(entry)

    assert log.records() == [other, another_seed, RECORD, later]
    assert log.records(scenario_id="late_payments") == [another_seed, RECORD, later]
    assert log.records(scenario_id="missing") == []


@pytest.mark.unit
def test_an_empty_log_has_no_records(log: FaultLog) -> None:
    assert log.records() == []


@pytest.mark.unit
def test_duckdb_stores_timestamps_in_utc(tmp_path: Path) -> None:
    log = DuckDBFaultLog(tmp_path / "sim.duckdb")
    in_mexico = RECORD.tick_start.astimezone(timezone(timedelta(hours=-6)))

    log.record(replace(RECORD, tick_start=in_mexico))

    [stored] = log.records()
    assert stored.tick_start == RECORD.tick_start
    assert stored.tick_start.tzinfo is UTC


@pytest.mark.unit
def test_duckdb_details_are_stored_as_json(tmp_path: Path) -> None:
    log = DuckDBFaultLog(tmp_path / "sim.duckdb")

    log.record(replace(RECORD, details={"factor": Decimal("17.5"), "countries": ("MX",)}))

    assert log.records()[0].details == {"factor": "17.5", "countries": ["MX"]}


@pytest.mark.unit
def test_duckdb_log_without_a_file_does_not_create_one(tmp_path: Path) -> None:
    log = DuckDBFaultLog(tmp_path / "missing" / "sim.duckdb")

    assert log.records() == []
    assert not log.path.exists()


@pytest.mark.unit
def test_duckdb_log_shares_the_file_with_the_clock(tmp_path: Path) -> None:
    path = tmp_path / "sim.duckdb"
    clock = SimulationClock.open(DuckDBClockStore(path), seed=1, start=START)
    clock.advance()

    DuckDBFaultLog(path).record(RECORD)

    assert DuckDBFaultLog(path).records() == [RECORD]
    assert SimulationClock.open(DuckDBClockStore(path)).current_tick == 1


@pytest.mark.unit
def test_clear_removes_only_one_seed(log: FaultLog) -> None:
    log.record(RECORD)
    log.record(replace(RECORD, seed=7))

    log.clear(seed=42)

    assert [r.seed for r in log.records()] == [7]


@pytest.mark.unit
def test_clearing_a_log_without_a_file_does_nothing(tmp_path: Path) -> None:
    log = DuckDBFaultLog(tmp_path / "sim.duckdb")

    log.clear(seed=1)

    assert not log.path.exists()
