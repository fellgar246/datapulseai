"""Simulation clock.

The simulator advances in ticks of one simulated hour. Ticks are numbered from 0,
and tick `n` covers the hour that starts at `start + n hours`. The clock state
(seed, start and current tick) is persisted, so successive runs continue where the
previous one stopped and keep using the same seed.

`current_tick` is the tick to simulate next, which is also the number of ticks
simulated so far. A runner reads it, generates and publishes that tick, and only
then calls `advance()`. If the run fails halfway, the tick is simulated again on
the next run; tick generation is deterministic, so the retry produces the same rows.
"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable

import duckdb

from datapulse_core.errors import ConflictError, InvalidInputError

__all__ = [
    "TICK",
    "ClockState",
    "ClockStore",
    "DuckDBClockStore",
    "InMemoryClockStore",
    "SimulationClock",
]

TICK = timedelta(hours=1)
"""Simulated time covered by one tick."""


@dataclass(frozen=True, slots=True)
class ClockState:
    """Persisted clock position. `start` is a UTC datetime on the hour."""

    seed: int
    start: datetime
    current_tick: int = 0

    def __post_init__(self) -> None:
        if self.start.tzinfo is None or self.start.utcoffset() is None:
            raise InvalidInputError(
                "start must be timezone-aware", context={"start": str(self.start)}
            )
        if self.start.minute or self.start.second or self.start.microsecond:
            raise InvalidInputError(
                "start must fall exactly on the hour", context={"start": self.start.isoformat()}
            )
        if self.current_tick < 0:
            raise InvalidInputError(
                "current_tick must not be negative", context={"current_tick": self.current_tick}
            )
        object.__setattr__(self, "start", self.start.astimezone(UTC))


@runtime_checkable
class ClockStore(Protocol):
    """Where the clock state lives between runs."""

    def load(self) -> ClockState | None:
        """Return the saved state, or `None` if the clock was never started."""
        ...

    def save(self, state: ClockState) -> None:
        """Persist `state`, replacing any previous one."""
        ...


class InMemoryClockStore:
    """A `ClockStore` that keeps the state in memory, for tests and one-off runs."""

    def __init__(self, state: ClockState | None = None) -> None:
        self._state = state

    def load(self) -> ClockState | None:
        return self._state

    def save(self, state: ClockState) -> None:
        self._state = state


class DuckDBClockStore:
    """A `ClockStore` backed by the `sim.clock` table of the simulator's DuckDB file.

    Each call opens and closes its own connection, so the file is not kept locked
    between ticks. Several named clocks can share one file.
    """

    def __init__(self, path: str | Path, *, name: str = "shopflow") -> None:
        self.path = Path(path)
        self.name = name

    def load(self) -> ClockState | None:
        if not self.path.exists():
            return None
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            row = connection.execute(
                f"select seed, start_utc, current_tick from {table} where name = ?", [self.name]
            ).fetchone()
        if row is None:
            return None
        seed, start_utc, current_tick = row
        return ClockState(seed=seed, start=start_utc.replace(tzinfo=UTC), current_tick=current_tick)

    def save(self, state: ClockState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(str(self.path)) as connection:
            table = self._ensure_table(connection)
            connection.execute(
                f"""
                insert or replace into {table} (name, seed, start_utc, current_tick, updated_at)
                values (?, ?, ?, ?, now())
                """,
                [self.name, state.seed, state.start.replace(tzinfo=None), state.current_tick],
            )

    @staticmethod
    def _ensure_table(connection: duckdb.DuckDBPyConnection) -> str:
        """Create `sim.clock` if needed and return its fully qualified name.

        DuckDB names the catalog after the file, so a file called `sim.duckdb` makes
        a bare `sim.clock` ambiguous; qualifying with the catalog avoids that.
        """
        row = connection.execute("select current_database()").fetchone()
        catalog = '"' + str(row[0] if row else "memory").replace('"', '""') + '"'
        table = f"{catalog}.sim.clock"
        connection.execute(f"create schema if not exists {catalog}.sim")
        # Timestamps are stored as naive UTC so reading them needs no timezone package.
        connection.execute(
            f"""
            create table if not exists {table} (
                name varchar primary key,
                seed bigint not null,
                start_utc timestamp not null,
                current_tick integer not null check (current_tick >= 0),
                updated_at timestamptz not null
            )
            """
        )
        return table


class SimulationClock:
    """Tracks which tick to simulate next and persists every step."""

    def __init__(self, store: ClockStore, state: ClockState) -> None:
        self._store = store
        self._state = state

    @classmethod
    def open(
        cls, store: ClockStore, *, seed: int | None = None, start: datetime | None = None
    ) -> "SimulationClock":
        """Resume the saved clock, or start a new one at tick 0.

        `seed` and `start` are required for a new clock. For an existing clock they
        may be omitted; if given, they must match the saved values.

        Raises:
            InvalidInputError: If there is no saved clock and `seed` or `start` is
                missing, or `start` is not an aware datetime on the hour.
            ConflictError: If `seed` or `start` differ from the saved clock.
        """
        saved = store.load()
        if saved is None:
            if seed is None or start is None:
                raise InvalidInputError("a new clock needs both seed and start")
            state = ClockState(seed=seed, start=start)
            store.save(state)
            return cls(store, state)

        # Building a state validates `start` the same way as for a new clock.
        requested_start = ClockState(seed=saved.seed, start=start).start if start else None
        requested = {"seed": (seed, saved.seed), "start": (requested_start, saved.start)}
        mismatched = {
            key: {"requested": str(wanted), "saved": str(current)}
            for key, (wanted, current) in requested.items()
            if wanted is not None and wanted != current
        }
        if mismatched:
            raise ConflictError(
                "the saved clock was started with different settings; reset it to change them",
                context=mismatched,
            )
        return cls(store, saved)

    @classmethod
    def reset(cls, store: ClockStore, *, seed: int, start: datetime) -> "SimulationClock":
        """Start the clock over at tick 0, discarding any saved position."""
        state = ClockState(seed=seed, start=start)
        store.save(state)
        return cls(store, state)

    @property
    def seed(self) -> int:
        return self._state.seed

    @property
    def start(self) -> datetime:
        return self._state.start

    @property
    def current_tick(self) -> int:
        """The tick to simulate next (equal to the number of ticks already simulated)."""
        return self._state.current_tick

    def tick_start(self, tick: int) -> datetime:
        """Return the UTC start of the hour that `tick` covers."""
        if tick < 0:
            raise InvalidInputError("tick must not be negative", context={"tick": tick})
        return self._state.start + tick * TICK

    def advance(self) -> int:
        """Record the current tick as simulated, persist, and return it."""
        completed = self._state.current_tick
        state = replace(self._state, current_tick=completed + 1)
        self._store.save(state)
        self._state = state
        return completed
