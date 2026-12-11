"""Validate and run read-only DuckDB queries through the warehouse port."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Set
from contextlib import AbstractContextManager
from dataclasses import dataclass
from math import isfinite
from time import monotonic
from typing import NoReturn

from pydantic import BaseModel, TypeAdapter
from sqlglot import Dialect, exp, parse, parse_one
from sqlglot.errors import ErrorLevel, SqlglotError
from sqlglot.expressions.dml import DML
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.tokenizer_core import TokenType

from datapulse_core.errors import (
    InvalidInputError,
    NotFoundError,
    QueryTimeoutError,
    WarehouseError,
)
from datapulse_core.interfaces import QueryResult, TableRef, Warehouse
from datapulse_core.metrics import GuardrailRule, record_guardrail_violation

__all__ = ["AgentSqlReader", "validate_sql"]

MAX_ROWS = 200
_DIALECT = "duckdb"
_SCHEMAS = frozenset({"raw", "staging", "marts"})
_FORBIDDEN = (exp.DDL, DML, exp.Command, exp.Into, exp.Lock, exp.NextValueFor, exp.Values)
# Restrict functions to analytic built-ins. Unknown functions may resolve to warehouse macros.
_FUNCTIONS = frozenset(
    {
        "ABS",
        "ARRAY_AGG",
        "AVG",
        "CASE",
        "CAST",
        "CEIL",
        "COALESCE",
        "CONCAT",
        "COUNT",
        "COUNT_IF",
        "CURRENT_DATE",
        "CURRENT_TIMESTAMP",
        "DATE_ADD",
        "DATE_DIFF",
        "DATE_TRUNC",
        "DENSE_RANK",
        "EXISTS",
        "EXTRACT",
        "FLOOR",
        "GREATEST",
        "IF",
        "LAG",
        "LEAD",
        "LEAST",
        "LENGTH",
        "LOWER",
        "MAX",
        "MEDIAN",
        "MIN",
        "NULLIF",
        "RANK",
        "REPLACE",
        "ROUND",
        "ROW_NUMBER",
        "STDDEV",
        "STDDEV_POP",
        "STDDEV_SAMP",
        "SUBSTRING",
        "SUM",
        "TIME_TO_STR",
        "TIMESTAMP_TRUNC",
        "TRIM",
        "TRY_CAST",
        "UPPER",
        "VARIANCE",
        "VARIANCE_POP",
    }
)


@dataclass(frozen=True, slots=True)
class _CheckedSelect:
    expression: exp.Select | exp.SetOperation
    relations: tuple[exp.Table, ...]
    capped: bool


class _PlanOperator(BaseModel):
    children: list[_PlanOperator]
    extra_info: dict[str, object]


_PLAN = TypeAdapter(list[_PlanOperator])


def validate_sql(sql: str) -> str:
    """Return a canonical SELECT with its effective row limit."""
    return _render(_checked_select(sql).expression)


class AgentSqlReader:
    """Run admitted queries on an injected warehouse opened in restricted read-only mode."""

    def __init__(
        self,
        warehouse: Callable[[], AbstractContextManager[Warehouse]],
        *,
        timeout_s: float = 5.0,
        max_estimated_rows: int = 1_000_000,
    ) -> None:
        if not isfinite(timeout_s) or timeout_s <= 0 or max_estimated_rows <= 0:
            raise InvalidInputError("SQL execution budgets must be positive and finite")
        self._warehouse = warehouse
        self._timeout_s = timeout_s
        self._max_estimated_rows = max_estimated_rows

    def query(
        self, sql: str, *, masked_columns: Mapping[str, Set[str]] | None = None
    ) -> QueryResult:
        """Check the plan and execute under one time budget and a 200-row response cap."""
        checked = _checked_select(sql)
        deadline = monotonic() + self._timeout_s
        try:
            with self._warehouse() as warehouse:
                catalog = _current_catalog(warehouse, deadline)
                if masked_columns and any(
                    _relation_id(table) in masked_columns for table in checked.relations
                ):
                    checked = _masked_select(checked, warehouse, masked_columns)
                # DuckDB can resolve a two-part name as either schema.table or catalog.table.
                for relation in checked.relations:
                    relation.set("catalog", exp.to_identifier(catalog, quoted=True))
                if checked.capped:
                    # Warehouse.query uses an extra row to detect truncation.
                    checked.expression.limit(MAX_ROWS + 1, copy=False)
                statement = _render(checked.expression)
                plan = warehouse.query(
                    f"EXPLAIN (FORMAT JSON) {statement}", timeout_s=_remaining(deadline)
                )
                _check_plan(plan, catalog, self._max_estimated_rows)
                return warehouse.query(statement, limit=MAX_ROWS, timeout_s=_remaining(deadline))
        except QueryTimeoutError:
            record_guardrail_violation("timeout")
            raise
        except WarehouseError:
            _reject("plan", "the warehouse could not plan or run the SQL query")


def _relation_id(table: exp.Table) -> str:
    return f"{table.db}.{table.name}"


def _masked_select(
    checked: _CheckedSelect, warehouse: Warehouse, masked_columns: Mapping[str, Set[str]]
) -> _CheckedSelect:
    """Bind column references before replacing sensitive physical sources."""
    schema: dict[str, dict[str, dict[str, str]]] = {}
    try:
        for relation in checked.relations:
            table = TableRef(relation.db, relation.name)
            tables = schema.setdefault(table.schema, {})
            if table.name not in tables:
                tables[table.name] = {
                    column.name.lower(): column.data_type for column in warehouse.get_schema(table)
                }
        qualified = qualify(
            checked.expression.copy(), dialect=_DIALECT, schema=dict(schema), identify=False
        )
    except (NotFoundError, SqlglotError, ValueError, RecursionError):
        _reject("schema", "cannot bind query columns for sensitive data masking")
    for relation in _relations(qualified):
        labels = masked_columns.get(_relation_id(relation))
        if not labels:
            continue
        columns = sorted(name for name in schema[relation.db][relation.name] if name in labels)
        if not columns:
            continue
        physical = relation.copy()
        physical.set("alias", None)
        projection = exp.Star(replace=[_masked_column(name) for name in columns])
        source = exp.select(projection).from_(physical).subquery(relation.alias_or_name)
        if alias := relation.args.get("alias"):
            source.set("alias", alias.copy())
        relation.replace(source)
    return _CheckedSelect(qualified, _relations(qualified), checked.capped)


def _masked_column(name: str) -> exp.Alias:
    """Bind a NULL to the source column's type so downstream SQL remains usable."""
    value = exp.Case(
        ifs=[exp.If(this=exp.true(), true=exp.Null())], default=exp.column(name, quoted=True)
    )
    return exp.Alias(this=value, alias=exp.to_identifier(name, quoted=True))


def _checked_select(sql: str) -> _CheckedSelect:
    try:
        tokens = Dialect.get_or_raise(_DIALECT).tokenize(sql)
        if not tokens or tokens[0].token_type not in (TokenType.SELECT, TokenType.WITH):
            _reject("statement", "agent SQL must be one SELECT statement")
        if any(token.token_type == TokenType.SEMICOLON for token in tokens[:-1]):
            _reject("statement", "agent SQL must be one SELECT statement")
        statements = [
            statement
            for statement in parse(sql, read=_DIALECT, error_level=ErrorLevel.RAISE)
            if statement is not None and not isinstance(statement, exp.Semicolon)
        ]
        if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
            _reject("statement", "agent SQL must be one SELECT statement")
        statement = statements[0]
        normalize_identifiers(statement, dialect=_DIALECT)
        for node in statement.walk():
            if isinstance(node, (*_FORBIDDEN, exp.Placeholder, exp.Parameter)):
                _reject(
                    "statement", "agent SQL must contain only SELECT queries and literal values"
                )
            if (
                isinstance(node, exp.Func)
                and not isinstance(node, exp.Connector)
                and (node.sql_name() not in _FUNCTIONS or isinstance(node.parent, exp.Dot))
            ):
                _reject("function", "agent SQL may use only approved analytic functions")
        relations = _relations(statement)
        for query in statement.find_all(exp.Select, exp.SetOperation):
            _literal_limit(query)
    except (SqlglotError, RecursionError):
        _reject("statement", "agent SQL must be valid DuckDB SELECT syntax")

    limit = _literal_limit(statement)
    capped = limit is None or limit > MAX_ROWS
    if capped:
        statement.limit(MAX_ROWS, copy=False)
    return _CheckedSelect(statement, relations, capped)


def _relations(statement: exp.Expr) -> tuple[exp.Table, ...]:
    cte_refs = {
        id(node)
        for scope in traverse_scope(statement)
        for node, source in scope.selected_sources.values()
        if isinstance(node, exp.Table)
        and isinstance(source, Scope)
        and not node.db
        and not node.catalog
    }
    relations = tuple(table for table in statement.find_all(exp.Table) if id(table) not in cte_refs)
    for table in relations:
        if not isinstance(table.this, exp.Identifier) or not isinstance(
            table.args.get("db"), exp.Identifier
        ):
            _reject(
                "schema", "agent SQL must specify a warehouse schema for each physical relation"
            )
        if table.catalog or table.db not in _SCHEMAS:
            _reject("schema", "agent SQL may read only raw, staging and marts in the warehouse")
    return relations


def _literal_limit(statement: exp.Query) -> int | None:
    limit = statement.args.get("limit")
    if limit is None:
        return None
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if (
        not isinstance(value, exp.Literal)
        or not value.is_int
        or not value.name.isdecimal()
        or limit.args.get("limit_options") is not None
    ):
        _reject("limit", "agent SQL LIMIT must be a nonnegative integer")
    try:
        return int(value.name)
    except ValueError:
        _reject("limit", "agent SQL LIMIT is too large to parse")


def _render(statement: exp.Expr) -> str:
    try:
        return statement.sql(dialect=_DIALECT, comments=False, unsupported_level=ErrorLevel.RAISE)
    except (SqlglotError, RecursionError):
        _reject("statement", "agent SQL could not be rendered as a DuckDB SELECT")


def _remaining(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise QueryTimeoutError("agent SQL exceeded its execution time budget")
    return remaining


def _current_catalog(warehouse: Warehouse, deadline: float) -> str:
    result = warehouse.query("SELECT current_database()", timeout_s=_remaining(deadline))
    catalog: object = result.rows[0][0] if result.rows and result.rows[0] else None
    if not isinstance(catalog, str) or not catalog:
        _reject("plan", "the warehouse catalog could not be identified")
    return catalog


def _check_plan(plan: QueryResult, catalog: str, budget: int) -> None:
    raw: object = next(
        (row[1] for row in plan.rows if len(row) == 2 and row[0] == "physical_plan"), None
    )
    if not isinstance(raw, str):
        _reject("plan", "the warehouse did not produce a physical query plan")
    try:
        operators = _PLAN.validate_json(raw)
        if not operators:
            _reject("plan", "the warehouse did not produce a physical query plan")
        while operators:
            operator = operators.pop()
            table = operator.extra_info.get("Table")
            if isinstance(table, str):
                relation = parse_one(table, read=_DIALECT, into=exp.Table)
                if (
                    relation.catalog.lower() != catalog.lower()
                    or relation.db.lower() not in _SCHEMAS
                ):
                    _reject(
                        "schema", "the query plan reads outside the permitted warehouse schemas"
                    )
            estimate = operator.extra_info.get("Estimated Cardinality")
            if isinstance(estimate, (str, int)) and int(estimate) > budget:
                _reject("cost", "the query plan exceeds the estimated row budget")
            operators.extend(operator.children)
    except (SqlglotError, ValueError):
        _reject("plan", "the warehouse returned an invalid physical query plan")


def _reject(rule: GuardrailRule, message: str) -> NoReturn:
    record_guardrail_violation(rule)
    raise InvalidInputError(message, context={"rule": rule}) from None
