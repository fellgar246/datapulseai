"""Compile basic quality rules into parameterized DuckDB queries."""

from dataclasses import dataclass
from typing import Any

from sqlglot import exp, parse_one

from datapulse_core.errors import InvalidInputError
from datapulse_core.interfaces import TableRef, Warehouse
from datapulse_quality.schema import (
    AcceptedValuesRule,
    NotNullRule,
    RangeRule,
    RegexRule,
    RowCountRule,
    Rule,
    Scalar,
    UniqueRule,
)

SAMPLE_LIMIT = 20
_DUCKDB_RELATION = (
    """query_table('"' || replace(current_database(), '"', '""') || '".' || $relation)"""
)


@dataclass(frozen=True, slots=True)
class RuleObservation:
    observed_value: int
    passed: bool
    failing_rows: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CompiledRule:
    sql: str
    params: dict[str, Scalar]
    threshold: dict[str, int | float]

    def evaluate(self, warehouse: Warehouse) -> RuleObservation:
        """Read the observed value and sample from the same warehouse snapshot."""
        result = warehouse.query(self.sql, self.params)
        observed = int(result.rows[0][0])
        passed = bool(result.rows[0][1])
        failing_rows = []
        if not passed and observed > 0:
            columns = result.columns[2:]
            failing_rows = [dict(zip(columns, row[2:], strict=True)) for row in result.rows]
        return RuleObservation(observed, passed, failing_rows)


def compile_rule(dataset: TableRef, rule: Rule, *, dialect: str = "duckdb") -> CompiledRule:
    """Compile a validated basic rule for its dataset."""
    if dialect != "duckdb":
        raise InvalidInputError(f"quality rule compilation does not support dialect {dialect!r}")

    # Resolve the current catalog explicitly when its name also belongs to a schema.
    relation = parse_one(_DUCKDB_RELATION, read=dialect, into=exp.Table)
    params: dict[str, Scalar] = {
        "relation": exp.table_(dataset.name, db=dataset.schema).sql(dialect=dialect, identify=True)
    }
    rows = exp.select("*").from_(relation)
    observed = exp.column("observed_value", table="rule_totals")
    threshold: dict[str, int | float]
    if isinstance(rule, RowCountRule):
        threshold = _bounds(rule)
        params.update(threshold)
        failed = _outside_bounds(observed, threshold)
    else:
        rows = _failing_rows(rows, rule, params)
        threshold = {"max_failing_rows": 0}
        failed = exp.GT(this=observed, expression=exp.Literal.number(0))

    sample = exp.select("*").from_("rule_rows").limit(SAMPLE_LIMIT).subquery("rule_sample")
    query = (
        exp.select(observed, failed.not_().as_("passed"), "rule_sample.*")
        .from_("rule_totals")
        .join(sample, on=failed, join_type="LEFT")
        .with_("rule_rows", as_=rows)
        .with_("rule_totals", as_=exp.select("COUNT(*) AS observed_value").from_("rule_rows"))
    )
    return CompiledRule(query.sql(dialect=dialect, identify=True, pretty=True), params, threshold)


def _failing_rows(rows: exp.Select, rule: Rule, params: dict[str, Scalar]) -> exp.Select:
    match rule:
        case NotNullRule(column=name):
            return rows.where(exp.Is(this=exp.column(name), expression=exp.Null()))
        case UniqueRule(column=name):
            column = exp.column(name)
            duplicate_count = exp.Window(
                this=exp.Count(this=exp.Star()), partition_by=[column.copy()]
            )
            return rows.where(exp.Is(this=column, expression=exp.Null()).not_()).qualify(
                exp.GT(this=duplicate_count, expression=exp.Literal.number(1))
            )
        case AcceptedValuesRule(column=name, values=values):
            keys = [f"value_{index}" for index in range(len(values))]
            params.update(zip(keys, values, strict=True))
            accepted = exp.In(
                this=exp.column(name), expressions=[exp.Placeholder(this=key) for key in keys]
            )
            return rows.where(accepted.not_())
        case RangeRule(column=name):
            bounds = _bounds(rule)
            params.update(bounds)
            return rows.where(_outside_bounds(exp.column(name), bounds))
        case RegexRule(column=name, pattern=pattern):
            params["pattern"] = pattern
            matches = exp.RegexpLike(
                this=exp.column(name), expression=exp.Placeholder(this="pattern")
            )
            return rows.where(matches.not_())
        case _:
            raise InvalidInputError(f"quality rule compilation does not support type {rule.type!r}")


def _bounds(rule: RangeRule | RowCountRule) -> dict[str, int | float]:
    return {
        name: value for name, value in (("min", rule.min), ("max", rule.max)) if value is not None
    }


def _outside_bounds(value: exp.Column, bounds: dict[str, int | float]) -> exp.Condition:
    comparisons: list[exp.Condition] = []
    if "min" in bounds:
        comparisons.append(exp.LT(this=value.copy(), expression=exp.Placeholder(this="min")))
    if "max" in bounds:
        comparisons.append(exp.GT(this=value.copy(), expression=exp.Placeholder(this="max")))
    return exp.or_(*comparisons)
