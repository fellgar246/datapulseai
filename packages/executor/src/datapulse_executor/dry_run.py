"""Sandboxed dry-run execution and impact measurement for remediation plans."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import suppress
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import Dataset, QualityRule, RemediationPlan
from datapulse_core.errors import DataPulseError, InvalidInputError, NotFoundError
from datapulse_core.interfaces import PartitionSpec, TableRef, Warehouse
from datapulse_core.models import (
    DryRunSummary,
    RemediationAction,
    RemediationPlanProposal,
    RiskLevel,
)
from datapulse_quality.compiler import compile_rule
from datapulse_quality.schema import Rule

__all__ = ["PROTECTED_SCHEMAS", "SANDBOX_SCHEMA", "dry_run_plan", "run_sandbox_dry_run"]

SANDBOX_SCHEMA = "sandbox"
PROTECTED_SCHEMAS = frozenset({"raw", "staging", "marts", "sim"})
_SQL_ACTIONS = frozenset({"sql_patch", "backfill", "quarantine"})
_NUMERIC_PREFIXES = (
    "INT",
    "BIGINT",
    "SMALLINT",
    "TINYINT",
    "HUGEINT",
    "UBIGINT",
    "UINTEGER",
    "DOUBLE",
    "FLOAT",
    "REAL",
    "DECIMAL",
    "NUMERIC",
)
_DISALLOWED_NODES = (exp.Command, exp.Copy, exp.Pragma, exp.Transaction)
_MUTATION_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Alter, exp.Drop)
_RULE_ADAPTER: TypeAdapter[Rule] = TypeAdapter(Rule)


def run_sandbox_dry_run(
    warehouse: Warehouse,
    plan: RemediationPlanProposal,
    *,
    partition: PartitionSpec | None = None,
    rules_by_table: Mapping[str, Sequence[Rule]] | None = None,
    sandbox_schema: str = SANDBOX_SCHEMA,
) -> DryRunSummary:
    """Clone target partitions into `sandbox`, apply rewritten statements, and measure impact.

    Production schemas (`raw`, `staging`, `marts`, `sim`) are never modified.
    """
    if sandbox_schema in PROTECTED_SCHEMAS or sandbox_schema != SANDBOX_SCHEMA:
        raise InvalidInputError(
            f"dry-run target schema must be {SANDBOX_SCHEMA!r}, got {sandbox_schema!r}",
            context={"sandbox_schema": sandbox_schema},
        )

    spec = partition or PartitionSpec()
    rules_map = rules_by_table or {}
    existing_tables = {(t.schema, t.name) for t in warehouse.list_tables()}

    cloned: dict[TableRef, TableRef] = {}
    backups: list[TableRef] = []
    for node_id in plan.target_nodes:
        source_ref = _parse_warehouse_table(node_id)
        if source_ref is None or (source_ref.schema, source_ref.name) not in existing_tables:
            continue
        if source_ref in cloned:
            continue
        sandbox_ref = warehouse.clone_partition(source_ref, spec, sandbox_schema)
        cloned[source_ref] = sandbox_ref

    before_metrics: dict[TableRef, tuple[int, dict[str, dict[str, float | None]]]] = {}
    failing_before = 0
    failing_after = 0
    error: str | None = None
    sample_diff: list[dict[str, Any]] = []

    try:
        for source_ref, sandbox_ref in cloned.items():
            backup_ref = TableRef(sandbox_schema, f"__dp_before_{sandbox_ref.name}")
            warehouse.execute(
                f"CREATE OR REPLACE TABLE {backup_ref.qualified} AS "
                f"SELECT * FROM {sandbox_ref.qualified}"
            )
            backups.append(backup_ref)
            before_metrics[source_ref] = _capture_metrics(warehouse, sandbox_ref)
            failing_before += _count_failing_rules(
                warehouse, sandbox_ref, rules_map.get(source_ref.qualified, ())
            )

        table_map = {(src.schema, src.name): sbx for src, sbx in cloned.items()}
        for statement in plan.statements:
            try:
                rewritten_list = _rewrite_statement_for_sandbox(
                    statement,
                    table_map,
                    dialect=warehouse.dialect,
                    sandbox_schema=sandbox_schema,
                    strict_sql=plan.action in _SQL_ACTIONS,
                )
            except DataPulseError as exc:
                error = str(exc)
                break
            if not rewritten_list:
                sample_diff.append({"operational_statement": statement})
                continue
            for rewritten in rewritten_list:
                try:
                    warehouse.execute(rewritten)
                except DataPulseError as exc:
                    error = str(exc)
                    break
            if error is not None:
                break

        total_rows_affected = 0
        for source_ref, sandbox_ref in cloned.items():
            failing_after += _count_failing_rules(
                warehouse, sandbox_ref, rules_map.get(source_ref.qualified, ())
            )
            backup_ref = TableRef(sandbox_schema, f"__dp_before_{sandbox_ref.name}")
            rows_affected = _count_changed_rows(warehouse, backup_ref, sandbox_ref)
            total_rows_affected += rows_affected
            rows_before, metrics_before = before_metrics[source_ref]
            rows_after, metrics_after = _capture_metrics(warehouse, sandbox_ref)
            sample_diff.append(
                {
                    "table": source_ref.qualified,
                    "sandbox_table": sandbox_ref.qualified,
                    "rows_before": rows_before,
                    "rows_after": rows_after,
                    "rows_affected": rows_affected,
                    "metrics_before": metrics_before,
                    "metrics_after": metrics_after,
                }
            )
    finally:
        for backup_ref in backups:
            with suppress(DataPulseError):
                warehouse.execute(f"DROP TABLE IF EXISTS {backup_ref.qualified}")

    passed = error is None and failing_after == 0
    return DryRunSummary(
        passed=passed,
        rows_affected=total_rows_affected,
        failing_checks_before=failing_before,
        failing_checks_after=failing_after,
        sample_diff=sample_diff,
        error=error,
    )


def dry_run_plan(
    sessions: sessionmaker[Session],
    warehouse: Warehouse,
    plan_id: UUID,
    *,
    partition: PartitionSpec | None = None,
    sandbox_schema: str = SANDBOX_SCHEMA,
) -> DryRunSummary:
    """Load a persisted `RemediationPlan`, dry-run it in `sandbox`, and save `dry_run`."""
    with session_scope(sessions) as session:
        plan_row = session.get(RemediationPlan, plan_id)
        if plan_row is None:
            raise NotFoundError("remediation plan not found", context={"plan_id": str(plan_id)})
        proposal = RemediationPlanProposal(
            action=cast(RemediationAction, plan_row.action),
            target_nodes=list(plan_row.target_nodes),
            statements=list(plan_row.statements),
            rollback=list(plan_row.rollback),
            risk=cast(RiskLevel, plan_row.risk),
            requires_approvers=plan_row.requires_approvers,
            rationale=plan_row.rationale,
        )
        rules_by_table = _load_enabled_rules(session, proposal.target_nodes)

    summary = run_sandbox_dry_run(
        warehouse,
        proposal,
        partition=partition,
        rules_by_table=rules_by_table,
        sandbox_schema=sandbox_schema,
    )

    with session_scope(sessions) as session:
        plan_row = session.get(RemediationPlan, plan_id)
        if plan_row is None:
            raise NotFoundError("remediation plan not found", context={"plan_id": str(plan_id)})
        plan_row.dry_run = summary.model_dump(mode="json")

    return summary


def _load_enabled_rules(session: Session, target_nodes: Sequence[str]) -> dict[str, list[Rule]]:
    table_names = [
        ref.qualified for node in target_nodes if (ref := _parse_warehouse_table(node)) is not None
    ]
    if not table_names:
        return {}
    rows = session.execute(
        select(Dataset.node_id, QualityRule.definition)
        .join(Dataset, QualityRule.dataset_id == Dataset.id)
        .where(Dataset.node_id.in_(table_names), QualityRule.is_enabled.is_(True))
    ).all()
    grouped: dict[str, list[Rule]] = defaultdict(list)
    for node_id, definition in rows:
        with suppress(Exception):
            grouped[str(node_id)].append(_RULE_ADAPTER.validate_python(definition))
    return dict(grouped)


def _parse_warehouse_table(node_id: str) -> TableRef | None:
    parts = node_id.split(".")
    if len(parts) < 2 or parts[0] == "source":
        return None
    try:
        return TableRef(schema=parts[0], name=parts[1])
    except ValueError:
        return None


def _rewrite_statement_for_sandbox(
    statement: str,
    table_map: Mapping[tuple[str, str], TableRef],
    *,
    dialect: str,
    sandbox_schema: str,
    strict_sql: bool,
) -> list[str]:
    try:
        parsed = parse(statement, read=dialect)
    except SqlglotError as exc:
        if strict_sql:
            raise InvalidInputError(
                f"invalid SQL statement in remediation plan: {exc}",
                context={"statement": statement},
            ) from exc
        return []

    expressions = [expr for expr in parsed if expr is not None]
    if not expressions:
        return []

    rewritten: list[str] = []
    for expr in expressions:
        if isinstance(expr, _DISALLOWED_NODES):
            if not strict_sql and isinstance(expr, exp.Command):
                return []
            raise InvalidInputError(
                f"statement type {type(expr).__name__} is not allowed in sandbox dry-run",
                context={"statement": statement},
            )
        if any(expr.find(node_type) is not None for node_type in _DISALLOWED_NODES):
            raise InvalidInputError(
                "disallowed SQL operation inside remediation statement",
                context={"statement": statement},
            )

        for table in expr.find_all(exp.Table):
            key = (table.db, table.name)
            if key in table_map:
                mapped = table_map[key]
                table.set("db", exp.to_identifier(mapped.schema))
                table.set("this", exp.to_identifier(mapped.name))
            elif not table.db:
                for mapped in table_map.values():
                    if mapped.name == table.name:
                        table.set("db", exp.to_identifier(mapped.schema))
                        break

        # Columns qualified with the schema (`raw.products.product_id`) must follow their
        # table into the sandbox too, or they still point at the production table.
        for column in expr.find_all(exp.Column):
            key = (column.db, column.table)
            if column.db and key in table_map:
                mapped = table_map[key]
                column.set("db", exp.to_identifier(mapped.schema))
                column.set("table", exp.to_identifier(mapped.name))

        _assert_mutations_confined_to_sandbox(expr, sandbox_schema)
        rewritten.append(expr.sql(dialect=dialect))
    return rewritten


def _assert_mutations_confined_to_sandbox(expr: exp.Expr, sandbox_schema: str) -> None:
    for node in expr.walk():
        if not isinstance(node, _MUTATION_NODES):
            continue
        target = node.this
        target_tables = (
            [target]
            if isinstance(target, exp.Table)
            else list(target.find_all(exp.Table))
            if isinstance(target, exp.Expr)
            else []
        )
        if not target_tables:
            raise InvalidInputError(
                "unable to verify mutation target table is inside sandbox schema"
            )
        for tbl in target_tables:
            if tbl.db in PROTECTED_SCHEMAS or tbl.db != sandbox_schema:
                raise InvalidInputError(
                    f"dry-run refused mutation targeting schema {tbl.db!r} "
                    f"(only {sandbox_schema!r} is writable)",
                    context={"table": f"{tbl.db}.{tbl.name}" if tbl.db else tbl.name},
                )


def _capture_metrics(
    warehouse: Warehouse, table: TableRef
) -> tuple[int, dict[str, dict[str, float | None]]]:
    count_res = warehouse.query(f"SELECT COUNT(*) FROM {table.qualified}")
    row_count = int(count_res.rows[0][0]) if count_res.rows else 0

    numeric_cols = [
        col.name
        for col in warehouse.get_schema(table)
        if col.data_type.upper().startswith(_NUMERIC_PREFIXES)
    ]
    if not numeric_cols:
        return row_count, {}

    select_exprs = [
        f'SUM("{col}") AS "{col}__sum", AVG("{col}") AS "{col}__avg"' for col in numeric_cols
    ]
    agg = warehouse.query(f"SELECT {', '.join(select_exprs)} FROM {table.qualified}")
    if not agg.rows:
        return row_count, {}

    values = agg.rows[0]
    metrics: dict[str, dict[str, float | None]] = {}
    for idx, col in enumerate(numeric_cols):
        raw_sum = values[idx * 2]
        raw_avg = values[idx * 2 + 1]
        metrics[col] = {
            "sum": _to_float(raw_sum),
            "avg": _to_float(raw_avg),
        }
    return row_count, metrics


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        return round(float(value), 6)
    return None


def _count_failing_rules(warehouse: Warehouse, sandbox_ref: TableRef, rules: Sequence[Rule]) -> int:
    failing = 0
    for rule in rules:
        compiled = compile_rule(sandbox_ref, rule, dialect=warehouse.dialect)
        if not compiled.evaluate(warehouse).passed:
            failing += 1
    return failing


def _count_changed_rows(warehouse: Warehouse, before_ref: TableRef, after_ref: TableRef) -> int:
    # `EXCEPT ALL` keeps duplicates, so removing a duplicated row counts as a change.
    removed = int(
        warehouse.query(
            f"SELECT COUNT(*) FROM ("
            f"SELECT * FROM {before_ref.qualified} EXCEPT ALL SELECT * FROM {after_ref.qualified}"
            f")"
        ).rows[0][0]
    )
    added = int(
        warehouse.query(
            f"SELECT COUNT(*) FROM ("
            f"SELECT * FROM {after_ref.qualified} EXCEPT ALL SELECT * FROM {before_ref.qualified}"
            f")"
        ).rows[0][0]
    )
    return max(removed, added)
