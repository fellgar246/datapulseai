"""Edge cases of the mutation implementations."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from datapulse_core.errors import ConfigurationError, InvalidInputError
from datapulse_simulator.faults import (
    DEFAULT_MUTATIONS,
    Activation,
    FaultEngine,
    InMemoryFaultLog,
    MutationContext,
    Scenario,
    TickBatch,
)
from datapulse_simulator.faults.mutations import (
    duplicate_batch,
    null_out,
    rename_column,
)
from datapulse_simulator.generators._random import derive_rng

START = datetime(2026, 1, 5, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _scenario(
    mutation: dict[str, Any], *, target: str = "source.orders", end: int | None = 9
) -> Scenario:
    return Scenario.model_validate(
        {
            "id": "probe",
            "title": "Probe",
            "target": target,
            "start_tick": 2,
            "end_tick": end,
            "mutation": mutation,
            "ground_truth": {
                "root_node": target,
                "category": "upstream_bug",
                "affected": ["raw.orders"],
            },
            "expected": {
                "detection_kinds": ["volume"],
                "max_ticks_to_detect": 1,
                "acceptable_actions": ["rerun"],
            },
        }
    )


def _rows(tick: int, count: int = 3) -> tuple[dict[str, Any], ...]:
    return tuple(
        {
            "order_id": tick * 100 + i,
            "customer_id": i + 1,
            "amount": Decimal("10.25") * (i + 1),
            "created_at": START + tick * HOUR,
            "updated_at": START + tick * HOUR,
        }
        for i in range(count)
    )


def _batch(tick: int, count: int = 3) -> TickBatch:
    return TickBatch(tick, START + tick * HOUR, {"orders": _rows(tick, count), "payments": ()})


def _context(scenario: Scenario, tick: int, *, history: bool = True) -> MutationContext:
    return MutationContext(
        activation=Activation(scenario, scenario.start_tick, scenario.end_tick),
        seed=1,
        tick=tick,
        tick_start=START + tick * HOUR,
        rng=derive_rng(1, f"probe:{tick}"),
        history=_batch if history else None,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("transform", "expected"),
    [
        ("value * 100", [1025, 2050, 3075]),
        ("value / 2", [Decimal("5.125"), Decimal("10.25"), Decimal("15.375")]),
        ("value + 1.5", [Decimal("11.75"), 22, Decimal("32.25")]),
        ("value - 0.25", [10, Decimal("20.25"), Decimal("30.50")]),
        (None, [Decimal("10.25"), Decimal("20.50"), Decimal("30.75")]),
    ],
)
def test_rename_column_transforms_values(transform: str | None, expected: list[Any]) -> None:
    mutation: dict[str, Any] = {"type": "rename_column", "column": "amount", "new_name": "total"}
    if transform:
        mutation["transform"] = transform
    scenario = _scenario(mutation)

    outcome = rename_column(_batch(3), _context(scenario, 3))

    assert [row["total"] for row in outcome.batch.rows("orders")] == expected
    assert list(outcome.batch.rows("orders")[0]) == [
        "order_id",
        "customer_id",
        "total",
        "created_at",
        "updated_at",
    ]
    assert outcome.rows_affected == 3


@pytest.mark.unit
def test_rename_column_keeps_nulls_and_converts_non_decimals() -> None:
    scenario = _scenario(
        {
            "type": "rename_column",
            "column": "customer_id",
            "new_name": "client_id",
            "transform": "value * 2",
        }
    )
    rows = ({**_rows(3)[0], "customer_id": None}, _rows(3)[1], {"order_id": 9})
    batch = _batch(3).with_rows("orders", rows)

    out = rename_column(batch, _context(scenario, 3)).batch.rows("orders")

    assert [row.get("client_id", "missing") for row in out] == [None, 4, "missing"]
    assert out[2] == {"order_id": 9}


@pytest.mark.unit
def test_mutations_never_modify_their_input() -> None:
    batch = _batch(4)
    snapshot = {name: tuple(dict(r) for r in rows) for name, rows in batch.datasets.items()}
    scenario = _scenario({"type": "null_out", "column": "customer_id", "fraction": 1})

    outcome = null_out(batch, _context(scenario, 4))

    assert all(r["customer_id"] is None for r in outcome.batch.rows("orders"))
    assert {name: tuple(dict(r) for r in rows) for name, rows in batch.datasets.items()} == snapshot


@pytest.mark.unit
def test_null_out_of_an_empty_dataset_changes_nothing() -> None:
    scenario = _scenario({"type": "null_out", "column": "customer_id", "fraction": 0.5})

    outcome = null_out(_batch(4, count=0), _context(scenario, 4))

    assert outcome.rows_affected == 0


@pytest.mark.unit
def test_duplicate_batch_with_three_copies_resends_two_earlier_ticks() -> None:
    scenario = _scenario({"type": "duplicate_batch", "copies": 3})

    outcome = duplicate_batch(_batch(5), _context(scenario, 5))

    order_ids = [r["order_id"] for r in outcome.batch.rows("orders")]
    assert order_ids == [500, 501, 502, 400, 401, 402, 300, 301, 302]
    assert outcome.details == {"resent_ticks": [4, 3]}
    assert [r["updated_at"] for r in outcome.batch.rows("orders")[3:]] == [START + 5 * HOUR] * 6


@pytest.mark.unit
def test_duplicate_batch_stops_at_tick_zero() -> None:
    scenario = _scenario({"type": "duplicate_batch", "copies": 4})

    outcome = duplicate_batch(_batch(1), _context(scenario, 1))

    assert outcome.details == {"resent_ticks": [0]}
    assert outcome.rows_affected == 3


@pytest.mark.unit
def test_mutations_that_need_history_fail_clearly_without_it() -> None:
    scenario = _scenario({"type": "duplicate_batch"})

    with pytest.raises(ConfigurationError, match="history"):
        duplicate_batch(_batch(5), _context(scenario, 5, history=False))


@pytest.mark.unit
def test_a_mutation_refuses_a_spec_of_another_type() -> None:
    scenario = _scenario({"type": "duplicate_batch"})

    with pytest.raises(ConfigurationError, match="NullOut"):
        null_out(_batch(5), _context(scenario, 5))


@pytest.mark.unit
def test_delay_source_holds_back_and_releases_every_row_once() -> None:
    scenario = _scenario({"type": "delay_source", "hours": 2}, end=4)
    engine = FaultEngine(
        seed=1, log=InMemoryFaultLog(), mutations=DEFAULT_MUTATIONS, history=_batch
    )
    engine.activate(scenario)

    delivered = {
        t: [r["order_id"] for r in engine.apply(_batch(t)).rows("orders")] for t in range(9)
    }

    assert delivered == {
        0: [0, 1, 2],
        1: [100, 101, 102],
        2: [],
        3: [],
        4: [200, 201, 202],
        5: [500, 501, 502, 300, 301, 302],
        6: [600, 601, 602, 400, 401, 402],
        7: [700, 701, 702],
        8: [800, 801, 802],
    }


@pytest.mark.unit
def test_deactivated_delay_still_releases_what_it_held_back() -> None:
    log = InMemoryFaultLog()
    engine = FaultEngine(seed=1, log=log, mutations=DEFAULT_MUTATIONS, history=_batch)
    engine.activate(_scenario({"type": "delay_source", "hours": 3}, end=None))

    delivered: list[int] = []
    for tick in range(12):
        if tick == 4:
            engine.deactivate("probe", at_tick=4)
        delivered += [r["order_id"] for r in engine.apply(_batch(tick)).rows("orders")]

    assert sorted(delivered) == sorted(r["order_id"] for t in range(12) for r in _rows(t))
    assert [r.tick for r in log.records()] == [2, 3, 4, 5, 6]


@pytest.mark.unit
def test_trailing_ticks_extend_when_the_mutation_runs() -> None:
    delayed = Activation(_scenario({"type": "delay_source", "hours": 3}, end=4), 2, 4)
    nulled = Activation(
        _scenario({"type": "null_out", "column": "customer_id", "fraction": 0.1}), 2, 4
    )

    assert [t for t in range(10) if delayed.applies_at(t)] == [2, 3, 4, 5, 6, 7]
    assert [t for t in range(10) if delayed.covers(t)] == [2, 3, 4]
    assert [t for t in range(10) if nulled.applies_at(t)] == [2, 3, 4]
    assert delayed.overlaps(Activation(delayed.scenario, 7, 8))
    assert not delayed.overlaps(Activation(delayed.scenario, 8, None))


@pytest.mark.unit
def test_division_by_zero_is_rejected_by_the_schema() -> None:
    with pytest.raises(ValueError, match="divide by zero"):
        _scenario(
            {
                "type": "rename_column",
                "column": "amount",
                "new_name": "x",
                "transform": "value / 0.0",
            }
        )


@pytest.mark.unit
def test_tick_batches_reject_negative_ticks_from_history() -> None:
    with pytest.raises(InvalidInputError):
        _batch(-1)
