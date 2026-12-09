"""Fault scenario files: their schema and how to load them.

A scenario is a YAML file, `evals/scenarios/<id>.yaml`, that describes one fault
with a known root cause:

```yaml
id: schema_drift_amount
title: Upstream renames amount to amount_cents
target: source.orders
start_tick: 30
end_tick: null            # active until deactivated
mutation:
  type: rename_column
  column: amount
  new_name: amount_cents
  transform: "value * 100"
ground_truth:
  root_node: source.orders
  category: schema_change
  affected: [raw.orders, staging.stg_orders, marts.daily_revenue]
expected:
  detection_kinds: [schema_change, null_rate]
  max_ticks_to_detect: 2
  acceptable_actions: [sql_patch, backfill]
```

`mutation.type` selects the parameters a mutation takes. Unknown keys are
rejected, so a typo never silently disables part of a scenario. `ground_truth`
is what the evaluator compares the platform's findings against, and `expected`
holds the pass criteria of the scenario.

`load_scenario()` validates one file and `load_scenarios()` a whole directory.
Both raise `InvalidInputError` that names the file and every invalid field (for
example `mutation.new_name: Field required`).
"""

import re
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from datapulse_core.errors import InvalidInputError
from datapulse_core.models import (
    LINEAGE_NODE_ID_PATTERN,
    AnomalyKind,
    RemediationAction,
    RootCauseCategory,
    RuleType,
)

__all__ = [
    "SOURCE_DATASETS",
    "AlterModel",
    "ChangeUnit",
    "DelaySource",
    "DetectionKind",
    "DropPartition",
    "DuplicateBatch",
    "Expected",
    "GroundTruth",
    "MutationSpec",
    "MutationType",
    "NullOut",
    "RenameColumn",
    "Scenario",
    "load_scenario",
    "load_scenarios",
]

SOURCE_DATASETS = ("customers", "products", "orders", "payments")
"""The ShopFlow source datasets; a data mutation targets `source.<dataset>`."""

_IDENTIFIER = r"[a-z_][a-z0-9_]*"

NodeId = Annotated[
    str,
    StringConstraints(pattern=LINEAGE_NODE_ID_PATTERN),
]
"""A lineage node: `<layer>.<name>[.<column>]`, for example `staging.stg_orders`."""

Identifier = Annotated[str, StringConstraints(pattern=rf"^{_IDENTIFIER}$")]
Fraction = Annotated[float, Field(gt=0, le=1)]
DetectionKind = Literal[AnomalyKind, RuleType]
"""How a fault is expected to be detected: an anomaly kind or a rule type."""

MutationType = Literal[
    "rename_column",
    "duplicate_batch",
    "delay_source",
    "null_out",
    "change_unit",
    "drop_partition",
    "alter_model",
]

_TRANSFORM = re.compile(r"^value\s*[*/+-]\s*\d+(\.\d+)?$")


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @property
    def trailing_ticks(self) -> int:
        """Ticks after the end of the window during which the fault still has effects."""
        return 0


class RenameColumn(_Spec):
    """The source renames `column` to `new_name`, optionally changing its values."""

    type: Literal["rename_column"]
    column: Identifier
    new_name: Identifier
    transform: str | None = Field(
        default=None,
        description="Arithmetic on the old value, such as `value * 100`.",
        pattern=_TRANSFORM.pattern,
    )

    @model_validator(mode="after")
    def _new_name_differs(self) -> "RenameColumn":
        if self.new_name == self.column:
            raise ValueError("new_name must differ from column")
        if self.transform is not None and re.search(r"/\s*0+(\.0+)?$", self.transform):
            raise ValueError("transform must not divide by zero")
        return self


class DuplicateBatch(_Spec):
    """The tick's batch of the target is delivered `copies` times."""

    type: Literal["duplicate_batch"]
    copies: Annotated[int, Field(ge=2, le=10)] = 2


class DelaySource(_Spec):
    """The target's data arrives `hours` ticks late."""

    type: Literal["delay_source"]
    hours: Annotated[int, Field(ge=1, le=168)]

    @property
    def trailing_ticks(self) -> int:
        """Data held back during the window keeps arriving for `hours` ticks after it."""
        return self.hours


class NullOut(_Spec):
    """A `fraction` of the target's rows lose the value of `column`."""

    type: Literal["null_out"]
    column: Identifier
    fraction: Fraction


class ChangeUnit(_Spec):
    """Rows matching `where` report `column` multiplied by `factor`.

    For example a region that starts reporting MXN instead of USD.
    """

    type: Literal["change_unit"]
    column: Identifier
    factor: Annotated[Decimal, Field(gt=0)]
    where: dict[Identifier, str] = Field(default_factory=dict[str, str])
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None


class DropPartition(_Spec):
    """The rows whose `column` equals `value` go missing."""

    type: Literal["drop_partition"]
    column: Identifier
    value: str


class AlterModel(_Spec):
    """A commit changes the transformation `model`; `patch` is relative to the scenario."""

    type: Literal["alter_model"]
    model: Identifier
    patch: Annotated[str, StringConstraints(min_length=1)]


MutationSpec = Annotated[
    RenameColumn | DuplicateBatch | DelaySource | NullOut | ChangeUnit | DropPartition | AlterModel,
    Field(discriminator="type"),
]


class GroundTruth(_Spec):
    """The real root cause of the fault, recorded in `sim.fault_log`."""

    root_node: NodeId
    category: RootCauseCategory
    affected: Annotated[list[NodeId], Field(min_length=1)]


class Expected(_Spec):
    """What the platform must achieve for the scenario to pass."""

    detection_kinds: Annotated[list[DetectionKind], Field(min_length=1)]
    max_ticks_to_detect: Annotated[int, Field(ge=1)]
    acceptable_actions: Annotated[list[RemediationAction], Field(min_length=1)]


class Scenario(_Spec):
    """A validated fault scenario.

    The mutation is active from `start_tick` to `end_tick`, both included; a null
    `end_tick` keeps it active until it is deactivated.
    """

    id: Identifier
    title: Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
    target: NodeId
    start_tick: Annotated[int, Field(ge=0)]
    end_tick: Annotated[int, Field(ge=0)] | None = None
    seed: int | None = None
    mutation: MutationSpec
    ground_truth: GroundTruth
    expected: Expected

    @model_validator(mode="after")
    def _consistent(self) -> "Scenario":
        if self.end_tick is not None and self.end_tick < self.start_tick:
            raise ValueError("end_tick must not be before start_tick")
        layer, _, name = self.target.partition(".")
        if self.mutation.type == "alter_model":
            if layer not in ("staging", "marts"):
                raise ValueError("an alter_model scenario must target a staging or marts model")
        elif layer != "source" or name not in SOURCE_DATASETS:
            raise ValueError(
                f"a {self.mutation.type} scenario must target one of "
                + ", ".join(f"source.{d}" for d in SOURCE_DATASETS)
            )
        return self

    @property
    def dataset(self) -> str | None:
        """The source dataset a data mutation changes, or `None` for `alter_model`."""
        layer, _, name = self.target.partition(".")
        return name if layer == "source" else None


def load_scenario(path: str | Path) -> Scenario:
    """Read and validate the scenario file at `path`.

    The scenario `id` must match the file name.

    Raises:
        InvalidInputError: If the file cannot be read or parsed, or a field is
            invalid. `context["errors"]` lists each problem with its field path.
    """
    path = Path(path)
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _invalid(path, [("", f"cannot read the file: {exc.strerror}")]) from None
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}: " if mark else ""
        raise _invalid(path, [("", f"{where}not valid YAML")]) from None

    if not isinstance(data, Mapping):
        raise _invalid(path, [("", "a scenario must be a mapping of fields")])
    try:
        scenario = Scenario.model_validate(data)
    except ValidationError as exc:
        raise _invalid(path, [_describe(error) for error in exc.errors()]) from None
    if scenario.id != path.stem:
        raise _invalid(path, [("id", f"must match the file name {path.stem!r}")])
    return scenario


def load_scenarios(directory: str | Path) -> dict[str, Scenario]:
    """Load every `*.yaml` scenario in `directory`, keyed by ID and sorted.

    Raises:
        InvalidInputError: If any file is invalid; the first invalid file is reported.
    """
    return {s.id: s for s in map(load_scenario, sorted(Path(directory).glob("*.yaml")))}


def _describe(error: Mapping[str, Any]) -> tuple[str, str]:
    # Drop the discriminator tag pydantic inserts ("mutation.rename_column.column").
    location = [
        str(part)
        for i, part in enumerate(error["loc"])
        if not (i > 0 and error["loc"][i - 1] == "mutation" and part in get_args(MutationType))
    ]
    message = str(error["msg"]).removeprefix("Value error, ")
    return ".".join(location), message


def _invalid(path: Path, problems: list[tuple[str, str]]) -> InvalidInputError:
    errors = [{"field": field, "message": message} for field, message in problems]
    summary = "; ".join(f"{f}: {m}" if f else m for f, m in problems)
    return InvalidInputError(
        f"invalid scenario {path}: {summary}", context={"path": str(path), "errors": errors}
    )
