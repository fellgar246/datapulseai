"""Compile quality rules into parameterized DuckDB queries."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlglot import Dialect, exp, parse, parse_one
from sqlglot.errors import ParseError, SqlglotError
from sqlglot.expressions.dml import DML
from sqlglot.tokenizer_core import TokenType

from datapulse_core.errors import InvalidInputError
from datapulse_core.interfaces import TableRef, Warehouse, validate_identifier
from datapulse_quality.schema import (
    AcceptedValuesRule,
    CustomSqlRule,
    FreshnessRule,
    NotNullRule,
    RangeRule,
    ReconciliationRule,
    ReferentialRule,
    RegexRule,
    RowCountRule,
    Rule,
    Scalar,
    UniqueRule,
)

SAMPLE_LIMIT = 20
_DUCKDB_RELATION = (
    """query_table('"' || replace(current_database(), '"', '""') || '".' || ${parameter})"""
)
_DURATION_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_DISALLOWED_SQL_NODES = (
    exp.DDL,
    DML,
    exp.Command,
    exp.Into,
    exp.Lock,
    exp.NextValueFor,
    exp.ReadCSV,
    exp.ReadParquet,
    exp.Anonymous,
)

type SqlParameter = Scalar | date | datetime | None
type _RowPredicateRule = (
    NotNullRule | UniqueRule | AcceptedValuesRule | RangeRule | RegexRule | ReferentialRule
)


@dataclass(frozen=True, slots=True)
class RuleObservation:
    observed_value: int | float | None
    passed: bool
    failing_rows: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class CompiledRule:
    sql: str
    params: dict[str, SqlParameter]
    threshold: dict[str, int | float]

    def evaluate(self, warehouse: Warehouse) -> RuleObservation:
        """Read the observed value and sample from the same warehouse snapshot."""
        result = warehouse.query(self.sql, self.params)
        observed, passed, has_sample = result.rows[0][:3]
        failing_rows = []
        if not passed and has_sample:
            columns = result.columns[3:]
            failing_rows = [dict(zip(columns, row[3:], strict=True)) for row in result.rows]
        return RuleObservation(observed, passed, failing_rows)


def compile_rule(
    dataset: TableRef,
    rule: Rule,
    *,
    dialect: str = "duckdb",
    as_of: datetime | None = None,
    parameters: Mapping[str, SqlParameter] | None = None,
) -> CompiledRule:
    """Compile a validated rule, binding optional SQL inputs and a freshness clock."""
    if dialect not in ("duckdb", "athena"):
        raise InvalidInputError(f"quality rule compilation does not support dialect {dialect!r}")
    sql_dialect = "trino" if dialect == "athena" else dialect

    params: dict[str, SqlParameter] = {}
    arguments = parameters or {}
    if isinstance(rule, ReconciliationRule):
        return _compile_reconciliation(rule, arguments, params, sql_dialect)

    if isinstance(rule, CustomSqlRule):
        rows = _rule_select(rule.sql, arguments, params, sql_dialect)
    else:
        relation = _table_relation(dataset, params, sql_dialect)
        rows = exp.select("*").from_(relation.as_("rule_source"))
        if isinstance(rule, FreshnessRule):
            return _compile_freshness(rows, rule, as_of, params, sql_dialect)
        if not isinstance(rule, RowCountRule):
            rows = _failing_rows(rows, rule, params, sql_dialect)

    observed = _total_column("observed_value")
    has_sample = exp.GT(this=observed.copy(), expression=exp.Literal.number(0))
    threshold: dict[str, int | float]
    if isinstance(rule, RowCountRule):
        threshold = _bounds(rule)
        params.update(threshold)
        failed = _outside_bounds(observed, threshold)
    else:
        threshold = {"max_failing_rows": 0}
        failed = has_sample.copy()
    totals = exp.select("COUNT(*) AS observed_value").from_("rule_rows")
    sql = _observation_sql(rows, totals, failed, has_sample, sql_dialect)
    return CompiledRule(sql, params, threshold)


def _table_relation(
    dataset: TableRef, params: dict[str, SqlParameter], dialect: str, parameter: str = "relation"
) -> exp.Table:
    """Resolve a dataset against the current catalog, including schema/catalog name clashes."""
    if dialect != "duckdb":
        return exp.table_(dataset.name, db=dataset.schema)
    params[parameter] = exp.table_(dataset.name, db=dataset.schema).sql(
        dialect=dialect, identify=True
    )
    return parse_one(_DUCKDB_RELATION.format(parameter=parameter), read=dialect, into=exp.Table)


def _total_column(name: str) -> exp.Column:
    return exp.column(name, table="rule_totals")


def _observation_sql(
    rows: exp.Query,
    totals: exp.Select,
    failed: exp.Condition,
    has_sample: exp.Expr,
    dialect: str,
) -> str:
    sample = exp.select("*").from_("rule_rows").limit(SAMPLE_LIMIT).subquery("rule_sample")
    query = (
        exp.select(
            _total_column("observed_value"),
            failed.not_().as_("passed"),
            has_sample.as_("has_sample"),
            "rule_sample.*",
        )
        .from_("rule_totals")
        .join(sample, on=failed, join_type="LEFT")
        .with_("rule_rows", as_=rows)
        .with_("rule_totals", as_=totals)
    )
    return query.sql(dialect=dialect, identify=True, pretty=True)


def _failing_rows(
    rows: exp.Select, rule: _RowPredicateRule, params: dict[str, SqlParameter], dialect: str
) -> exp.Select:
    match rule:
        case NotNullRule(column=name):
            return rows.where(exp.Is(this=exp.column(name), expression=exp.Null()))
        case UniqueRule(column=key):
            columns = (
                [exp.column(name) for name in key] if isinstance(key, list) else [exp.column(key)]
            )
            if isinstance(key, str):
                rows = rows.where(exp.Is(this=columns[0].copy(), expression=exp.Null()).not_())
            duplicate_count = exp.Window(this=exp.Count(this=exp.Star()), partition_by=columns)
            return rows.qualify(exp.GT(this=duplicate_count, expression=exp.Literal.number(1)))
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
        case ReferentialRule(column=name, ref=reference):
            table_name, _, key = reference.rpartition(".")
            target = _table_relation(TableRef.parse(table_name), params, dialect, "reference")
            source_key = exp.column(name, table="rule_source")
            target_key = exp.column(key, table="rule_target")
            matching = (
                exp.select("1")
                .from_(target.as_("rule_target"))
                .where(exp.EQ(this=target_key, expression=source_key.copy()))
            )
            present = exp.Is(this=source_key, expression=exp.Null()).not_()
            return rows.where(present, exp.Exists(this=matching).not_())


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


def _compile_freshness(
    rows: exp.Select,
    rule: FreshnessRule,
    as_of: datetime | None,
    params: dict[str, SqlParameter],
    dialect: str,
) -> CompiledRule:
    reference: exp.Expr = exp.func("EPOCH", exp.CurrentTimestamp())
    if as_of is not None:
        if as_of.utcoffset() is None:
            raise InvalidInputError("freshness reference time must be timezone-aware")
        params["as_of_epoch"] = as_of.timestamp()
        reference = exp.Placeholder(this="as_of_epoch")

    max_lag_seconds = int(rule.max_lag[:-1]) * _DURATION_SECONDS[rule.max_lag[-1]]
    params["max_lag_seconds"] = max_lag_seconds
    latest = exp.func("EPOCH", exp.Max(this=exp.column(rule.column)))
    age = exp.Sub(this=reference, expression=latest).as_("observed_value")
    totals = exp.select(age, "COUNT(*) AS row_count").from_("rule_rows")
    failed = _missing_or_above("max_lag_seconds")
    has_sample = exp.GT(this=_total_column("row_count"), expression=exp.Literal.number(0))
    sql = _observation_sql(rows, totals, failed, has_sample, dialect)
    return CompiledRule(sql, params, {"max_lag_seconds": max_lag_seconds})


def _compile_reconciliation(
    rule: ReconciliationRule,
    arguments: Mapping[str, SqlParameter],
    params: dict[str, SqlParameter],
    dialect: str,
) -> CompiledRule:
    left = _rule_select(rule.left, arguments, params, dialect)
    right = _rule_select(rule.right, arguments, params, dialect)
    rows = exp.select(
        exp.cast(left.subquery(), "DOUBLE").as_("left_value"),
        exp.cast(right.subquery(), "DOUBLE").as_("right_value"),
    )
    difference = (
        exp.select(
            """CASE
               WHEN NOT ISFINITE(left_value) OR NOT ISFINITE(right_value) THEN NULL
               WHEN left_value = 0 AND right_value = 0 THEN 0.0
               ELSE ABS((right_value - left_value) / NULLIF(left_value, 0)) * 100.0
           END AS difference_pct"""
        )
        .from_("rule_rows")
        .subquery("comparison")
    )
    totals = exp.select(
        "CASE WHEN ISFINITE(difference_pct) THEN difference_pct END AS observed_value"
    ).from_(difference)
    params["tolerance_pct"] = rule.tolerance_pct
    failed = _missing_or_above("tolerance_pct")
    sql = _observation_sql(rows, totals, failed, exp.Boolean(this=True), dialect)
    return CompiledRule(sql, params, {"tolerance_pct": rule.tolerance_pct})


def _missing_or_above(threshold: str) -> exp.Condition:
    observed = _total_column("observed_value")
    return exp.or_(
        exp.Is(this=observed.copy(), expression=exp.Null()),
        exp.GT(this=observed, expression=exp.Placeholder(this=threshold)),
    )


def _rule_select(
    sql: str, arguments: Mapping[str, SqlParameter], params: dict[str, SqlParameter], dialect: str
) -> exp.Query:
    try:
        try:
            parsed = parse(sql, read=dialect)
        except ParseError:
            # DuckDB's prefix alias syntax conflicts with some :name projections.
            parsed = parse(sql, read="postgres")
            if not any(statement and statement.find(exp.Placeholder) for statement in parsed):
                raise
    except SqlglotError as exc:
        raise InvalidInputError("rule SQL must be a valid SELECT statement") from exc
    statements = [
        node for node in parsed if node is not None and not isinstance(node, exp.Semicolon)
    ]
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise InvalidInputError("rule SQL must contain a single SELECT statement")

    statement = statements[0]
    if isinstance(statement, exp.SetOperation) and not any(
        token.token_type == TokenType.SELECT
        for token in Dialect.get_or_raise(dialect).tokenize(sql)
    ):
        raise InvalidInputError("rule SQL must contain a single SELECT statement")
    for node in statement.walk():
        if isinstance(node, _DISALLOWED_SQL_NODES):
            raise InvalidInputError("rule SQL must be a read-only SELECT with recognized functions")
        if isinstance(node, exp.Table) and not isinstance(node.this, exp.GenerateSeries):
            try:
                if not isinstance(node.this, exp.Identifier):
                    raise ValueError("expected a table name")
                for part in node.parts:
                    validate_identifier(part.name)
            except ValueError:
                raise InvalidInputError("rule SQL must use named warehouse tables") from None
        if isinstance(node, exp.Placeholder):
            try:
                key = validate_identifier(node.name, "SQL parameter")
            except ValueError:
                raise InvalidInputError("rule SQL requires named parameters") from None
            if key not in arguments:
                raise InvalidInputError(f"missing rule SQL parameter {key!r}")
            bound_name = f"rule_input_{key}"
            params[bound_name] = arguments[key]
            node.set("this", bound_name)
    return statement
