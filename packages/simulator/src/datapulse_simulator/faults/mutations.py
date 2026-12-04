"""Mutation implementations: how each kind of fault changes a tick's rows.

`DEFAULT_MUTATIONS` maps data mutation types to their fault-engine functions.
Mutations return a new batch and leave the input untouched.

- `rename_column`: the source renames a column on every row and may change its
  values with simple arithmetic (`value * 100` turns dollars into cents).
- `null_out`: a random `fraction` of rows lose the value of a column.
- `duplicate_batch`: a retry re-sends earlier batches. With `copies: n`, each
  tick in the window also carries the rows of the previous `n - 1` ticks again,
  with `updated_at` moved forward by the delay, as if they had been written
  again. Incremental extraction therefore picks them up a second time.
- `delay_source`: rows produced during the window are held back and arrive
  `hours` ticks late, with `updated_at` moved forward by the delay and their
  original `created_at`. Every row still arrives exactly once, so the fault
  keeps releasing rows for `hours` ticks after the window ends.
- `change_unit`: values matching the scenario's filters are multiplied.
- `drop_partition`: matching rows disappear, along with the payments of omitted orders.

Mutations that re-send or release earlier rows regenerate those ticks through
the engine's history, so they need no state between ticks.
"""

import re
from collections.abc import Callable, Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any

from datapulse_core.errors import ConfigurationError
from datapulse_simulator.faults.engine import (
    Mutation,
    MutationContext,
    MutationOutcome,
    Row,
    TickBatch,
)
from datapulse_simulator.faults.schema import (
    ChangeUnit,
    DelaySource,
    DropPartition,
    DuplicateBatch,
    NullOut,
    RenameColumn,
)

__all__ = [
    "DEFAULT_MUTATIONS",
    "change_unit",
    "delay_source",
    "drop_partition",
    "duplicate_batch",
    "null_out",
    "rename_column",
]

_TICK = timedelta(hours=1)
_TRANSFORM = re.compile(r"^value\s*([*/+-])\s*(\d+(?:\.\d+)?)$")


def rename_column(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """Rename `column` to `new_name` on every row of the target, applying `transform`."""
    spec = _spec(context, RenameColumn)
    dataset = _dataset(context)
    convert = _transform(spec.transform)
    rows = [_renamed(row, spec.column, spec.new_name, convert) for row in batch.rows(dataset)]
    return MutationOutcome(
        batch.with_rows(dataset, rows),
        rows_affected=len(rows),
        details={"column": spec.column, "new_name": spec.new_name, "transform": spec.transform},
    )


def null_out(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """Set `column` to null on a random `fraction` of the target's rows."""
    spec = _spec(context, NullOut)
    dataset = _dataset(context)
    rows = list(batch.rows(dataset))
    chosen = context.rng.sample(range(len(rows)), round(len(rows) * spec.fraction))
    for index in chosen:
        rows[index] = {**rows[index], spec.column: None}
    return MutationOutcome(
        batch.with_rows(dataset, rows),
        rows_affected=len(chosen),
        details={"column": spec.column, "fraction": spec.fraction},
    )


def duplicate_batch(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """Re-send the target's rows of the previous `copies - 1` ticks."""
    spec = _spec(context, DuplicateBatch)
    dataset = _dataset(context)
    resent: list[Row] = []
    resent_ticks: list[int] = []
    for delay in range(1, spec.copies):
        tick = context.tick - delay
        if tick < 0:
            break
        resent += _shifted(context.batch_at(tick).rows(dataset), delay)
        resent_ticks.append(tick)
    return MutationOutcome(
        batch.with_rows(dataset, [*batch.rows(dataset), *resent]),
        rows_affected=len(resent),
        details={"resent_ticks": resent_ticks},
    )


def delay_source(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """Hold back the target's rows produced during the window for `hours` ticks."""
    spec = _spec(context, DelaySource)
    dataset = _dataset(context)
    activation = context.activation

    in_window = activation.covers(context.tick)
    held_back = batch.rows(dataset) if in_window else ()
    on_time = () if in_window else batch.rows(dataset)
    produced_at = context.tick - spec.hours
    released: tuple[Row, ...] = ()
    if produced_at >= 0 and activation.covers(produced_at):
        released = _shifted(context.batch_at(produced_at).rows(dataset), spec.hours)

    details: dict[str, Any] = {"held_back": len(held_back), "released": len(released)}
    if released:
        details["released_from_tick"] = produced_at
    return MutationOutcome(
        batch.with_rows(dataset, [*on_time, *released]),
        rows_affected=len(held_back),
        details=details,
    )


def change_unit(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """Multiply the matching values while preserving the reported currency by default."""
    spec = _spec(context, ChangeUnit)
    dataset = _dataset(context)
    rows: list[Row] = []
    changed = 0
    for row in batch.rows(dataset):
        value = row.get(spec.column)
        if value is not None and all(
            row.get(column) == match for column, match in spec.where.items()
        ):
            row = {**row, spec.column: Decimal(str(value)) * spec.factor}
            if spec.currency is not None:
                row = {**row, "currency": spec.currency}
            changed += 1
        rows.append(row)
    return MutationOutcome(
        batch.with_rows(dataset, rows),
        changed,
        {
            "column": spec.column,
            "factor": str(spec.factor),
            "where": spec.where,
            "currency": spec.currency,
        },
    )


def drop_partition(batch: TickBatch, context: MutationContext) -> MutationOutcome:
    """Remove a partition and suppress payments for orders removed from this batch."""
    spec = _spec(context, DropPartition)
    dataset = _dataset(context)
    kept: list[Row] = []
    dropped: list[Row] = []
    for row in batch.rows(dataset):
        (dropped if row.get(spec.column) == spec.value else kept).append(row)
    result = batch.with_rows(dataset, kept)
    details: dict[str, Any] = {"column": spec.column, "value": spec.value}
    if dataset == "orders" and "payments" in batch.datasets:
        dropped_ids = {row["order_id"] for row in dropped}
        payments = [row for row in batch.rows("payments") if row["order_id"] not in dropped_ids]
        details["payments_dropped"] = len(batch.rows("payments")) - len(payments)
        result = result.with_rows("payments", payments)
    return MutationOutcome(result, len(dropped), details)


DEFAULT_MUTATIONS: Mapping[str, Mutation] = {
    "rename_column": rename_column,
    "null_out": null_out,
    "duplicate_batch": duplicate_batch,
    "delay_source": delay_source,
    "change_unit": change_unit,
    "drop_partition": drop_partition,
}
"""The mutations implemented so far, by mutation type."""


def _spec[T](context: MutationContext, kind: type[T]) -> T:
    spec = context.scenario.mutation
    if not isinstance(spec, kind):
        raise ConfigurationError(
            f"mutation {spec.type!r} cannot be applied by the {kind.__name__} implementation",
            context={"scenario_id": context.scenario.id},
        )
    return spec


def _dataset(context: MutationContext) -> str:
    dataset = context.scenario.dataset
    if dataset is None:  # pragma: no cover - the schema only allows source targets here
        raise ConfigurationError(
            "a data mutation needs a source target", context={"scenario_id": context.scenario.id}
        )
    return dataset


def _shifted(rows: tuple[Row, ...], ticks: int) -> tuple[Row, ...]:
    delay = ticks * _TICK
    return tuple({**row, "updated_at": row["updated_at"] + delay} for row in rows)


def _renamed(row: Row, column: str, new_name: str, convert: Callable[[Any], Any]) -> Row:
    if column not in row:
        return row
    renamed = {(new_name if key == column else key): value for key, value in row.items()}
    renamed[new_name] = convert(row[column])
    return renamed


def _identity(value: Any) -> Any:
    return value


def _transform(expression: str | None) -> Callable[[Any], Any]:
    """Return a function that applies `value <op> <number>` to non-null values."""
    if expression is None:
        return _identity
    match = _TRANSFORM.match(expression)
    if match is None:  # pragma: no cover - the schema validates the expression
        raise ConfigurationError("invalid transform", context={"transform": expression})
    operator, operand = match.group(1), Decimal(match.group(2))

    def convert(value: Any) -> Any:
        if value is None:
            return None
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        result = {
            "*": number * operand,
            "/": number / operand,
            "+": number + operand,
            "-": number - operand,
        }[operator]
        return int(result) if result == result.to_integral_value() else result

    return convert
