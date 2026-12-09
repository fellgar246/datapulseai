"""Trace dbt output columns to physical input columns and persist the graph."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlglot import MappingSchema, exp, parse, parse_one
from sqlglot.errors import SqlglotError
from sqlglot.lineage import Node as SqlNode
from sqlglot.lineage import lineage  # pyright: ignore[reportUnknownVariableType]
from sqlglot.optimizer import Scope, build_scope, traverse_scope
from sqlglot.optimizer.qualify import qualify

from datapulse_core.db.tables import LAYERS, Dataset
from datapulse_core.errors import NotFoundError
from datapulse_core.interfaces import ColumnSchema, TableRef, Warehouse
from datapulse_core.logging import get_logger
from datapulse_core.models import LINEAGE_NODE_ID_PATTERN
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.repository import LineageRepository

__all__ = ["ColumnLineage", "CompiledModel", "extract_column_lineage", "import_column_lineage"]

_log = get_logger(__name__)
_DIALECT = "duckdb"
_VALID_COLUMN = re.compile(LINEAGE_NODE_ID_PATTERN)

type _SqlSchema = dict[str, dict[str, dict[str, str]]]


@dataclass(frozen=True, slots=True)
class CompiledModel:
    table: TableRef
    sql: str | None
    relation_name: str | None = None


@dataclass(frozen=True, slots=True)
class ColumnLineage:
    """Output columns eligible for reconciliation and their confirmed upstream edges."""

    outputs: tuple[str, ...]
    edges: tuple[Edge, ...]


class _WarehouseSchemas:
    def __init__(self, warehouse: Warehouse) -> None:
        self._warehouse = warehouse
        self._schemas: dict[TableRef, tuple[ColumnSchema, ...]] = {}
        self._tables: list[TableRef] | None = None

    def columns(self, table: TableRef) -> tuple[ColumnSchema, ...]:
        if table not in self._schemas:
            try:
                self._schemas[table] = tuple(self._warehouse.get_schema(table))
            except NotFoundError:
                self._schemas[table] = ()
        return self._schemas[table]

    def resolve(self, table: exp.Table) -> TableRef | None:
        if not isinstance(table.this, exp.Identifier):
            return None
        if table.db:
            try:
                return TableRef(table.db.lower(), table.name.lower())
            except ValueError:
                return None
        if self._tables is None:
            self._tables = self._warehouse.list_tables()
        matches = [relation for relation in self._tables if relation.name == table.name.lower()]
        return matches[0] if len(matches) == 1 else None


def extract_column_lineage(warehouse: Warehouse, models: Sequence[CompiledModel]) -> ColumnLineage:
    """Analyze compiled queries with catalog schemas without running the queries."""
    schemas = _WarehouseSchemas(warehouse)
    outputs: list[str] = []
    edges: list[Edge] = []
    for model in models:
        extracted = _model_lineage(model, schemas)
        outputs.extend(extracted.outputs)
        edges.extend(extracted.edges)
    return ColumnLineage(tuple(outputs), tuple(edges))


def _model_lineage(model: CompiledModel, schemas: _WarehouseSchemas) -> ColumnLineage:
    table = model.table.qualified
    columns = schemas.columns(model.table)
    if not model.sql or not columns:
        _warn(table, "missing_compiled_sql" if not model.sql else "missing_model_schema")
        return ColumnLineage((), ())

    try:
        statements = parse(model.sql, read=_DIALECT)
        if len(statements) != 1 or not isinstance(query := statements[0], exp.Query):
            _warn(table, "expected_one_query")
            return ColumnLineage((), ())
        catalog = (
            parse_one(model.relation_name, into=exp.Table, read=_DIALECT).catalog.lower()
            if model.relation_name
            else ""
        )
        schema = _qualifying_schema(query, schemas, catalog)
        qualified_schema = MappingSchema(dict(schema), dialect=_DIALECT)
        qualified = qualify(
            query,
            dialect=_DIALECT,
            schema=qualified_schema,
            allow_partial_qualification=True,
            validate_qualify_columns=False,
            identify=False,
        )
        scope = build_scope(qualified)
        if scope is None or not isinstance(scope.expression, exp.Query):
            _warn(table, "missing_query_scope")
            return ColumnLineage((), ())
    except (SqlglotError, RecursionError) as exc:
        _warn(table, type(exc).__name__)
        return ColumnLineage((), ())

    projections = Counter(scope.expression.named_selects)
    outputs: list[str] = []
    edges: list[Edge] = []
    for column in columns:
        name = column.name.lower()
        target = _column_id(model.table, name)
        if target is None:
            _warn(table, "invalid_column_id", column=column.name)
            continue
        outputs.append(target)
        if projections[name] != 1:
            _warn(table, "missing_or_ambiguous_projection", column=column.name)
            continue
        edges.extend(_column_edges(scope, qualified_schema, schema, target, name))
    return ColumnLineage(tuple(outputs), tuple(edges))


def _qualifying_schema(query: exp.Query, schemas: _WarehouseSchemas, catalog: str) -> _SqlSchema:
    schema: _SqlSchema = {}
    for scope in traverse_scope(query):
        for source in scope.sources.values():
            if not isinstance(source, exp.Table):
                continue
            if source.catalog and catalog and source.catalog.lower() != catalog:
                continue
            table = schemas.resolve(source)
            if table is None:
                # Keep an ambiguous unqualified name from matching a qualified sibling.
                if not source.db:
                    source.set("db", exp.to_identifier("_unresolved_lineage"))
                continue
            if columns := schemas.columns(table):
                source.set("catalog", None)
                source.set("db", exp.to_identifier(table.schema))
                schema.setdefault(table.schema, {})[table.name] = {
                    column.name.lower(): column.data_type for column in columns
                }
    return schema


def _column_edges(
    scope: Scope, qualified_schema: MappingSchema, schema: _SqlSchema, target: str, name: str
) -> list[Edge]:
    try:
        root = lineage(
            name,
            scope.expression,
            qualified_schema,
            dialect=_DIALECT,
            scope=scope,
            trim_selects=False,
        )
        sources, unresolved = _upstream_columns(root, schema)
    except (SqlglotError, ValueError, RecursionError) as exc:
        _warn(target.rsplit(".", 1)[0], type(exc).__name__, column=name)
        return []
    if unresolved or target in sources:
        _warn(target.rsplit(".", 1)[0], "unresolved_upstream", column=name)
    return [Edge(source, target, "sqlglot") for source in sorted(sources - {target})]


def _upstream_columns(root: SqlNode, schema: _SqlSchema) -> tuple[set[str], bool]:
    columns: set[str] = set()
    unresolved = False
    seen: set[int] = set()
    pending = [root]
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        expression = node.expression
        if isinstance(expression, exp.Table):
            upstream = _table_column(expression, node.name, schema)
            if upstream is None:
                unresolved = True
            else:
                columns.add(upstream)
        elif isinstance(expression, (exp.Placeholder, exp.Star, exp.Query)):
            unresolved = True
        else:
            pending.extend(node.downstream)
    return columns, unresolved


def _table_column(table: exp.Table, leaf: str, schema: _SqlSchema) -> str | None:
    columns = schema.get(table.db, {}).get(table.name)
    if table.catalog or columns is None:
        return None
    name = parse_one(leaf, into=exp.Column, read=_DIALECT).name.lower()
    return _column_id(TableRef(table.db, table.name), name) if name in columns else None


def _column_id(table: TableRef, column: str) -> str | None:
    layer = table.schema if table.schema in LAYERS else "source"
    identifier = f"{layer}.{table.name}.{column}"
    return identifier if _VALID_COLUMN.fullmatch(identifier) else None


def _warn(model: str, reason: str, *, column: str | None = None) -> None:
    _log.warning("column_lineage_unresolved", model=model, column=column, reason=reason)


def import_column_lineage(session: Session, lineage_graph: ColumnLineage) -> None:
    """Refresh SQL-derived dependencies for the analyzed output columns."""
    if not lineage_graph.outputs:
        return
    columns = set(lineage_graph.outputs) | {edge.upstream for edge in lineage_graph.edges}
    parents = {column: column.rsplit(".", 1)[0] for column in columns}
    tables = set(parents.values())
    catalog = {
        row.node_id: row.id
        for row in session.execute(
            select(Dataset.node_id, Dataset.id).where(Dataset.node_id.in_(tables))
        )
    }
    repository = LineageRepository(session)
    for table in sorted(tables):
        repository.upsert_node(Node(table, dataset_id=catalog.get(table)))
    keys = {
        column: repository.upsert_node(Node(column, dataset_id=catalog.get(parents[column])))
        for column in sorted(columns)
    }
    incoming: dict[UUID, set[UUID]] = {keys[column]: set() for column in lineage_graph.outputs}
    for edge in lineage_graph.edges:
        incoming[keys[edge.downstream]].add(keys[edge.upstream])
    repository.sync_incoming_edges("sqlglot", incoming)
