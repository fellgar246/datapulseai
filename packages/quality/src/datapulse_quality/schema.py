"""Validated declarations for YAML data quality rules."""

from typing import Annotated, Literal, Self, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    PlainValidator,
    StringConstraints,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from datapulse_core.interfaces import TableRef, validate_identifier
from datapulse_core.models import Severity


def _table(value: str) -> str:
    return TableRef.parse(value).qualified


def _column(value: str) -> str:
    return validate_identifier(value, "column")


def _reference(value: str) -> str:
    table, _, column = value.rpartition(".")
    TableRef.parse(table)
    validate_identifier(column, "reference column")
    return value


type NonBlank = Annotated[str, StringConstraints(pattern=r"\S")]
type DatasetName = Annotated[str, AfterValidator(_table)]
type ColumnName = Annotated[str, AfterValidator(_column)]
type ColumnList = Annotated[list[ColumnName], Field(min_length=1)]
type ColumnReference = Annotated[str, AfterValidator(_reference)]
type Duration = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]*[smhd]$")]
type Scalar = str | bool | int | FiniteFloat

_COLUMN = TypeAdapter(ColumnName)
_COLUMN_LIST = TypeAdapter(ColumnList)


def _unique_key(value: object) -> str | list[str]:
    adapter = _COLUMN_LIST if isinstance(value, list) else _COLUMN
    return adapter.validate_python(value, strict=True)


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class _Rule(_Spec):
    id: NonBlank
    severity: Severity = "medium"


class _ColumnRule(_Rule):
    column: ColumnName


class NotNullRule(_ColumnRule):
    type: Literal["not_null"]


class UniqueRule(_Rule):
    type: Literal["unique"]
    column: Annotated[
        ColumnName | ColumnList,
        PlainValidator(_unique_key, json_schema_input_type=ColumnName | ColumnList),
    ]


class AcceptedValuesRule(_ColumnRule):
    type: Literal["accepted_values"]
    values: Annotated[list[Scalar], Field(min_length=1)]


def _validate_bounds(minimum: int | float | None, maximum: int | float | None) -> None:
    if minimum is None and maximum is None:
        raise ValueError("at least one of min and max is required")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("min must be less than or equal to max")


class RangeRule(_ColumnRule):
    type: Literal["range"]
    min: FiniteFloat | None = None
    max: FiniteFloat | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _validate_bounds(self.min, self.max)
        return self


class RegexRule(_ColumnRule):
    type: Literal["regex"]
    pattern: Annotated[str, StringConstraints(min_length=1)]


class RowCountRule(_Rule):
    type: Literal["row_count"]
    min: Annotated[int, Field(ge=0)] | None = None
    max: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def _bounds(self) -> Self:
        _validate_bounds(self.min, self.max)
        return self


class FreshnessRule(_ColumnRule):
    type: Literal["freshness"]
    max_lag: Duration


class ReferentialRule(_ColumnRule):
    type: Literal["referential"]
    ref: ColumnReference


class ReconciliationRule(_Rule):
    type: Literal["reconciliation"]
    left: NonBlank
    right: NonBlank
    tolerance_pct: Annotated[FiniteFloat, Field(ge=0)]


class CustomSqlRule(_Rule):
    type: Literal["custom_sql"]
    sql: NonBlank


type Rule = Annotated[
    NotNullRule
    | UniqueRule
    | AcceptedValuesRule
    | RangeRule
    | RegexRule
    | RowCountRule
    | FreshnessRule
    | ReferentialRule
    | ReconciliationRule
    | CustomSqlRule,
    Field(discriminator="type"),
]


class RuleDefaults(_Spec):
    severity: Severity = "medium"


class RuleSet(_Spec):
    """A YAML document with one dataset's fully resolved rules."""

    dataset: DatasetName
    owner: NonBlank | None = None
    defaults: RuleDefaults = Field(default_factory=RuleDefaults)
    rules: list[Rule]

    @field_validator("rules", mode="before")
    @classmethod
    def _inherit_severity(cls, value: object, info: ValidationInfo) -> object:
        defaults = info.data.get("defaults")
        if not isinstance(defaults, RuleDefaults) or not isinstance(value, list):
            return value
        return [
            {"severity": defaults.severity, **cast(dict[object, object], rule)}
            if isinstance(rule, dict)
            else rule
            for rule in cast(list[object], value)
        ]
