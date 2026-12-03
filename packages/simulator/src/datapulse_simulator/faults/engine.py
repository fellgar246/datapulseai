"""The fault injector: applies active scenarios to each tick and records them.

A runner generates a tick, wraps the rows in a `TickBatch`, passes it through
`FaultEngine.apply()` and publishes what comes back. For every scenario active at
that tick, the engine runs the scenario's mutation on the batch and writes a
`FaultRecord` to the fault log, so the log holds one row per scenario and tick.

A scenario is active from its start tick to its end tick, both included. Its
YAML gives the default window, `activate()` can override it, and `deactivate()`
ends it early. Some faults outlast their window: data delayed during the window
keeps arriving afterwards, so the engine keeps calling such a mutation for its
`trailing_ticks` after the end.

Mutations are looked up by type in a registry. Each one is a callable that
receives the batch and a `MutationContext` and returns a `MutationOutcome`. Its
random draws come from `context.rng`, a stream derived from the run seed, the
scenario and the tick, so re-running a tick mutates it the same way. A mutation
that needs the rows of another tick (to re-send or release them) asks
`context.batch_at()`, which regenerates that tick through the `history` callable
given to the engine.
"""

import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol

from datapulse_core.errors import (
    ConfigurationError,
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from datapulse_simulator.entities import Customer, Order, Payment, Product
from datapulse_simulator.faults.log import FaultLog, FaultRecord
from datapulse_simulator.faults.schema import Scenario
from datapulse_simulator.generators._random import derive_rng, require_aware

__all__ = [
    "Activation",
    "FaultEngine",
    "Mutation",
    "MutationContext",
    "MutationOutcome",
    "Row",
    "TickBatch",
]

type Row = Mapping[str, Any]
"""One source row, by column name. Mutations may rename, add or drop columns."""


@dataclass(frozen=True, slots=True)
class TickBatch:
    """The rows one tick publishes, by source dataset (`orders`, `payments`, ...)."""

    tick: int
    tick_start: datetime
    datasets: Mapping[str, tuple[Row, ...]] = field(default_factory=dict[str, tuple[Row, ...]])

    def __post_init__(self) -> None:
        if self.tick < 0:
            raise InvalidInputError("tick must not be negative", context={"tick": self.tick})
        require_aware("tick_start", self.tick_start)

    @classmethod
    def from_entities(
        cls,
        tick: int,
        tick_start: datetime,
        *,
        customers: Iterable[Customer] = (),
        products: Iterable[Product] = (),
        orders: Iterable[Order] = (),
        payments: Iterable[Payment] = (),
    ) -> "TickBatch":
        """Build a batch from generated entities."""
        datasets = {
            "customers": tuple(asdict(c) for c in customers),
            "products": tuple(asdict(p) for p in products),
            "orders": tuple(asdict(o) for o in orders),
            "payments": tuple(asdict(p) for p in payments),
        }
        return cls(tick, tick_start, datasets)

    def rows(self, dataset: str) -> tuple[Row, ...]:
        """Return the rows of `dataset`, or none if the batch does not carry it."""
        return self.datasets.get(dataset, ())

    def with_rows(self, dataset: str, rows: Iterable[Row]) -> "TickBatch":
        """Return a copy of the batch whose `dataset` holds `rows`."""
        return replace(self, datasets={**self.datasets, dataset: tuple(rows)})


@dataclass(frozen=True, slots=True)
class MutationOutcome:
    """The mutated batch, how many rows changed, and facts worth logging."""

    batch: TickBatch
    rows_affected: int = 0
    details: Mapping[str, Any] = field(default_factory=dict[str, Any])


class Mutation(Protocol):
    """Changes a tick's batch the way a scenario describes."""

    def __call__(self, batch: TickBatch, context: "MutationContext") -> MutationOutcome: ...


@dataclass(frozen=True, slots=True)
class Activation:
    """A scenario active from `start_tick` to `end_tick`, both included (`None`: open)."""

    scenario: Scenario
    start_tick: int
    end_tick: int | None = None

    def covers(self, tick: int) -> bool:
        """Whether the fault is active at `tick`."""
        return self.start_tick <= tick and (self.end_tick is None or tick <= self.end_tick)

    def applies_at(self, tick: int) -> bool:
        """Whether the mutation runs at `tick`: inside the window or its trailing ticks."""
        last = self._last_tick
        return self.start_tick <= tick and (last is None or tick <= last)

    def overlaps(self, other: "Activation") -> bool:
        """Whether the two activations run their mutation at a common tick."""
        mine, theirs = self._last_tick, other._last_tick
        return (theirs is None or self.start_tick <= theirs) and (
            mine is None or other.start_tick <= mine
        )

    @property
    def _last_tick(self) -> int | None:
        if self.end_tick is None:
            return None
        return self.end_tick + self.scenario.mutation.trailing_ticks


@dataclass(frozen=True, slots=True)
class MutationContext:
    """What a mutation knows about the tick it changes."""

    activation: Activation
    seed: int
    tick: int
    tick_start: datetime
    rng: random.Random
    history: Callable[[int], TickBatch] | None = None

    @property
    def scenario(self) -> Scenario:
        """The scenario being applied."""
        return self.activation.scenario

    def batch_at(self, tick: int) -> TickBatch:
        """Return the unmutated batch of `tick`, regenerated through the engine's history.

        Raises:
            ConfigurationError: If the engine was created without a history.
        """
        if self.history is None:
            raise ConfigurationError(
                f"mutation {self.scenario.mutation.type!r} needs the history of earlier ticks; "
                "create the FaultEngine with history=",
                context={"scenario_id": self.scenario.id},
            )
        return self.history(tick)


class FaultEngine:
    """Applies the active scenarios to each tick and records every application.

    Args:
        seed: Seed of the simulation run; mutations draw from streams derived from it.
        log: Where each application is recorded.
        mutations: Mutation implementations by mutation type.
        activations: Scenarios already active, for example restored after a restart.
        history: Returns the unmutated batch of any tick; needed by mutations that
            re-send or release the rows of other ticks.
    """

    def __init__(
        self,
        *,
        seed: int,
        log: FaultLog,
        mutations: Mapping[str, Mutation],
        activations: Iterable[Activation] = (),
        history: Callable[[int], TickBatch] | None = None,
    ) -> None:
        self._seed = seed
        self._history = history
        self._log = log
        self._mutations = dict(mutations)
        self._activations: list[Activation] = []
        for activation in activations:
            self._add(activation)

    @property
    def activations(self) -> tuple[Activation, ...]:
        """Every activation, ordered by start tick and scenario ID."""
        return tuple(self._activations)

    def activate(
        self, scenario: Scenario, *, start_tick: int | None = None, end_tick: int | None = None
    ) -> Activation:
        """Activate `scenario` and return the activation.

        Without `start_tick` and `end_tick` the window is the one in the scenario
        file. Otherwise the given values are used, and an omitted `end_tick` leaves
        the scenario active until it is deactivated.

        Raises:
            InvalidInputError: If the window is invalid.
            ConfigurationError: If no mutation implements the scenario's mutation type.
            ConflictError: If the scenario is already active during part of the window.
        """
        start = scenario.start_tick if start_tick is None else start_tick
        end = scenario.end_tick if start_tick is None and end_tick is None else end_tick
        if start < 0 or (end is not None and end < start):
            raise InvalidInputError(
                "the activation window must start at tick 0 or later and not end before it starts",
                context={"scenario_id": scenario.id, "start_tick": start, "end_tick": end},
            )
        activation = Activation(scenario, start, end)
        self._add(activation)
        return activation

    def deactivate(self, scenario_id: str, *, at_tick: int) -> None:
        """Stop applying `scenario_id` from `at_tick` on.

        Activations that started earlier end at `at_tick - 1`; those that would only
        start at `at_tick` or later are dropped.
        A fault with trailing effects still releases, after the new end, the data it
        held back before it.

        Raises:
            NotFoundError: If the scenario is not active at or after `at_tick`.
        """
        kept: list[Activation] = []
        changed = False
        for activation in self._activations:
            open_from_here = activation.end_tick is None or activation.end_tick >= at_tick
            if activation.scenario.id != scenario_id or not open_from_here:
                kept.append(activation)
                continue
            changed = True
            if activation.start_tick < at_tick:
                kept.append(replace(activation, end_tick=at_tick - 1))
        if not changed:
            raise NotFoundError(
                f"scenario {scenario_id!r} is not active at or after tick {at_tick}",
                context={"scenario_id": scenario_id, "tick": at_tick},
            )
        self._activations = kept

    def active_at(self, tick: int) -> list[Activation]:
        """Return the activations whose mutation runs at `tick`, in the order they are applied."""
        return [a for a in self._activations if a.applies_at(tick)]

    def apply(self, batch: TickBatch) -> TickBatch:
        """Apply every scenario active at the batch's tick, record each, and return the result.

        Scenarios are applied in order of start tick and then ID, each to the output
        of the previous one.
        """
        for activation in self.active_at(batch.tick):
            scenario = activation.scenario
            context = MutationContext(
                activation=activation,
                seed=self._seed,
                tick=batch.tick,
                tick_start=batch.tick_start,
                rng=derive_rng(self._seed, f"fault:{scenario.id}:{batch.tick}"),
                history=self._history,
            )
            outcome = self._mutations[scenario.mutation.type](batch, context)
            if outcome.batch.tick != batch.tick or outcome.rows_affected < 0:
                raise ConfigurationError(
                    f"mutation {scenario.mutation.type!r} returned an invalid outcome",
                    context={"scenario_id": scenario.id, "tick": batch.tick},
                )
            self._log.record(
                FaultRecord(
                    seed=self._seed,
                    scenario_id=scenario.id,
                    tick=batch.tick,
                    tick_start=batch.tick_start,
                    mutation=scenario.mutation.type,
                    target=scenario.target,
                    root_node=scenario.ground_truth.root_node,
                    category=scenario.ground_truth.category,
                    affected=tuple(scenario.ground_truth.affected),
                    rows_affected=outcome.rows_affected,
                    details=outcome.details,
                )
            )
            batch = outcome.batch
        return batch

    def _add(self, activation: Activation) -> None:
        scenario = activation.scenario
        if scenario.mutation.type not in self._mutations:
            raise ConfigurationError(
                f"no mutation implements {scenario.mutation.type!r}",
                context={"scenario_id": scenario.id, "mutation": scenario.mutation.type},
            )
        clashes: Sequence[Activation] = [
            a for a in self._activations if a.scenario.id == scenario.id and a.overlaps(activation)
        ]
        if clashes:
            raise ConflictError(
                f"scenario {scenario.id!r} is already active during that window",
                context={
                    "scenario_id": scenario.id,
                    "active": [(a.start_tick, a.end_tick) for a in clashes],
                },
            )
        self._activations.append(activation)
        self._activations.sort(key=lambda a: (a.start_tick, a.scenario.id))
