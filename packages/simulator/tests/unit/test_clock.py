"""Tests for the simulation clock and its stores."""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from datapulse_core.errors import ConflictError, InvalidInputError
from datapulse_simulator.clock import (
    TICK,
    ClockState,
    ClockStore,
    DuckDBClockStore,
    InMemoryClockStore,
    SimulationClock,
)

START = datetime(2026, 1, 5, tzinfo=UTC)


@pytest.mark.unit
def test_a_new_clock_starts_at_tick_zero_and_is_saved() -> None:
    store = InMemoryClockStore()

    clock = SimulationClock.open(store, seed=42, start=START)

    assert (clock.seed, clock.start, clock.current_tick) == (42, START, 0)
    assert store.load() == ClockState(seed=42, start=START, current_tick=0)


@pytest.mark.unit
def test_advance_returns_the_completed_tick_and_persists_the_next_one() -> None:
    store = InMemoryClockStore()
    clock = SimulationClock.open(store, seed=42, start=START)

    completed = [clock.advance() for _ in range(3)]

    assert completed == [0, 1, 2]
    assert clock.current_tick == 3
    assert store.load() == ClockState(seed=42, start=START, current_tick=3)


@pytest.mark.unit
def test_open_resumes_the_saved_clock_without_arguments() -> None:
    store = InMemoryClockStore(ClockState(seed=7, start=START, current_tick=12))

    clock = SimulationClock.open(store)

    assert (clock.seed, clock.current_tick) == (7, 12)


@pytest.mark.unit
def test_open_accepts_matching_settings_in_any_timezone() -> None:
    store = InMemoryClockStore(ClockState(seed=7, start=START, current_tick=3))
    same_instant = START.astimezone(timezone(timedelta(hours=-6)))

    clock = SimulationClock.open(store, seed=7, start=same_instant)

    assert clock.current_tick == 3


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kwargs", "conflicting"),
    [
        ({"seed": 8}, {"seed"}),
        ({"start": START + TICK}, {"start"}),
        ({"seed": 8, "start": START + TICK}, {"seed", "start"}),
    ],
)
def test_open_rejects_settings_that_differ_from_the_saved_clock(
    kwargs: dict[str, object], conflicting: set[str]
) -> None:
    store = InMemoryClockStore(ClockState(seed=7, start=START, current_tick=3))

    with pytest.raises(ConflictError) as raised:
        SimulationClock.open(store, **kwargs)  # type: ignore[arg-type]

    assert set(raised.value.context) == conflicting


@pytest.mark.unit
def test_a_new_clock_needs_seed_and_start() -> None:
    with pytest.raises(InvalidInputError, match="needs both seed and start"):
        SimulationClock.open(InMemoryClockStore(), seed=1)


@pytest.mark.unit
def test_reset_starts_over_with_new_settings() -> None:
    store = InMemoryClockStore(ClockState(seed=7, start=START, current_tick=30))

    clock = SimulationClock.reset(store, seed=9, start=START + TICK)

    assert (clock.seed, clock.start, clock.current_tick) == (9, START + TICK, 0)
    assert store.load() == ClockState(seed=9, start=START + TICK)


@pytest.mark.unit
def test_tick_start_maps_ticks_to_hours() -> None:
    clock = SimulationClock.open(InMemoryClockStore(), seed=1, start=START)

    assert clock.tick_start(0) == START
    assert clock.tick_start(25) == START + timedelta(hours=25)
    with pytest.raises(InvalidInputError, match="tick must not be negative"):
        clock.tick_start(-1)


@pytest.mark.unit
def test_state_normalises_start_to_utc() -> None:
    state = ClockState(seed=1, start=datetime(2026, 1, 5, 7, tzinfo=timezone(timedelta(hours=7))))

    assert state.start == START
    assert state.start.tzinfo is UTC


@pytest.mark.unit
@pytest.mark.parametrize(
    ("start", "tick", "message"),
    [
        (datetime(2026, 1, 5), 0, "timezone-aware"),
        (datetime(2026, 1, 5, 0, 30, tzinfo=UTC), 0, "on the hour"),
        (datetime(2026, 1, 5, 0, 0, 1, tzinfo=UTC), 0, "on the hour"),
        (START, -1, "current_tick must not be negative"),
    ],
)
def test_invalid_state_is_rejected(start: datetime, tick: int, message: str) -> None:
    with pytest.raises(InvalidInputError, match=message):
        ClockState(seed=1, start=start, current_tick=tick)


@pytest.mark.unit
def test_open_validates_the_requested_start_of_an_existing_clock() -> None:
    store = InMemoryClockStore(ClockState(seed=1, start=START))

    with pytest.raises(InvalidInputError, match="timezone-aware"):
        SimulationClock.open(store, start=datetime(2026, 1, 5))


@pytest.mark.unit
def test_stores_satisfy_the_protocol(tmp_path: Path) -> None:
    assert isinstance(InMemoryClockStore(), ClockStore)
    assert isinstance(DuckDBClockStore(tmp_path / "sim.duckdb"), ClockStore)


@pytest.mark.unit
def test_duckdb_store_persists_the_clock_between_runs(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "sim.duckdb"
    first_run = SimulationClock.open(DuckDBClockStore(path), seed=42, start=START)
    for _ in range(5):
        first_run.advance()

    second_run = SimulationClock.open(DuckDBClockStore(path))

    assert (second_run.seed, second_run.start, second_run.current_tick) == (42, START, 5)
    assert second_run.start.tzinfo is UTC


@pytest.mark.unit
def test_duckdb_store_reports_no_state_before_the_first_save(tmp_path: Path) -> None:
    path = tmp_path / "sim.duckdb"

    assert DuckDBClockStore(path).load() is None
    assert not path.exists()

    DuckDBClockStore(path, name="other").save(ClockState(seed=1, start=START))

    assert DuckDBClockStore(path).load() is None


@pytest.mark.unit
def test_duckdb_store_keeps_named_clocks_apart(tmp_path: Path) -> None:
    path = tmp_path / "sim.duckdb"
    DuckDBClockStore(path, name="a").save(ClockState(seed=1, start=START, current_tick=4))
    DuckDBClockStore(path, name="b").save(ClockState(seed=2, start=START, current_tick=9))
    DuckDBClockStore(path, name="a").save(ClockState(seed=1, start=START, current_tick=5))

    assert DuckDBClockStore(path, name="a").load() == ClockState(1, START, 5)
    assert DuckDBClockStore(path, name="b").load() == ClockState(2, START, 9)
    with duckdb.connect(str(path), read_only=True) as connection:
        assert connection.execute("select count(*) from sim.sim.clock").fetchone() == (2,)
