"""Execute approved remediation plans with independent approval verification and rollback."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.approvals import ApprovalService
from datapulse_core.audit import record_audit
from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import Dataset, QualityRule, RemediationPlan
from datapulse_core.errors import DataPulseError, NotFoundError, PermissionDeniedError
from datapulse_core.events import EventBus, plan_executed_event
from datapulse_core.interfaces import TableRef, Warehouse
from datapulse_core.models import DomainEvent
from datapulse_executor.promote import apply_statements, cleanup_snapshots, snapshot_tables
from datapulse_executor.rollback import restore_snapshots
from datapulse_quality.compiler import compile_rule
from datapulse_quality.schema import Rule

__all__ = ["ExecutionResult", "PlanExecutor"]

_SQL_ACTIONS = frozenset({"sql_patch", "backfill", "quarantine"})
_RULE_ADAPTER: TypeAdapter[Rule] = TypeAdapter(Rule)


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Final outcome of executing an approved remediation plan."""

    plan_id: UUID
    incident_id: UUID
    outcome: Literal["promoted", "rolled_back"]
    failing_checks_after: int
    error: str | None = None


class PlanExecutor:
    """Apply, verify, promote or roll back approved plans using `datapulse_executor` credentials."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        warehouse: Warehouse,
        *,
        event_bus: EventBus | None = None,
        on_event: Callable[[DomainEvent], None] | None = None,
        actor: str = "executor",
    ) -> None:
        self._sessions = sessions
        self._warehouse = warehouse
        self._event_bus = event_bus
        self._on_event = on_event
        self._actor = actor
        self._approvals = ApprovalService()

    def execute(self, plan_id: UUID) -> ExecutionResult:
        """Verify approvals independently, apply statements, verify checks, promote or roll back."""
        with session_scope(self._sessions) as session:
            plan = session.get(RemediationPlan, plan_id, with_for_update=True)
            if plan is None:
                raise NotFoundError("remediation plan not found", context={"plan_id": str(plan_id)})
            if not self._approvals.has_sufficient_approvals(session, plan_id):
                raise PermissionDeniedError(
                    "remediation plan does not have sufficient approvals for execution",
                    context={
                        "plan_id": str(plan_id),
                        "status": plan.status,
                        "requires_approvers": plan.requires_approvers,
                    },
                )
            incident_id = plan.incident_id
            action = plan.action
            target_nodes = list(plan.target_nodes)
            statements = list(plan.statements)
            rules_by_table = _load_enabled_rules(session, target_nodes)
            plan.status = "executing"

        existing_tables = {(t.schema, t.name) for t in self._warehouse.list_tables()}
        target_tables: list[TableRef] = []
        for node_id in target_nodes:
            ref = _parse_warehouse_table(node_id)
            if (
                ref is not None
                and (ref.schema, ref.name) in existing_tables
                and ref not in target_tables
            ):
                target_tables.append(ref)

        snapshots = snapshot_tables(self._warehouse, target_tables)
        apply_error: str | None = None
        failing_after = 0

        try:
            apply_statements(self._warehouse, statements, strict_sql=action in _SQL_ACTIONS)
            for table in target_tables:
                for rule in rules_by_table.get(table.qualified, ()):
                    compiled = compile_rule(table, rule, dialect=self._warehouse.dialect)
                    if not compiled.evaluate(self._warehouse).passed:
                        failing_after += 1
        except DataPulseError as exc:
            apply_error = str(exc)

        outcome: Literal["promoted", "rolled_back"]
        if apply_error is None and failing_after == 0:
            cleanup_snapshots(self._warehouse, snapshots)
            outcome = "promoted"
            new_status = "executed"
            executed_at: datetime | None = datetime.now(UTC)
        else:
            restore_snapshots(self._warehouse, snapshots)
            outcome = "rolled_back"
            new_status = "rolled_back"
            executed_at = None

        with session_scope(self._sessions) as session:
            plan = session.get(RemediationPlan, plan_id, with_for_update=True)
            if plan is not None:
                plan.status = new_status
                if executed_at is not None:
                    plan.executed_at = executed_at
            record_audit(
                session,
                actor=self._actor,
                action=f"plan.{outcome}",
                resource_type="remediation_plan",
                resource_id=plan_id,
                details={
                    "incident_id": str(incident_id),
                    "outcome": outcome,
                    "failing_checks_after": failing_after,
                    "error": apply_error,
                },
            )

        event = plan_executed_event(plan_id=plan_id, outcome=outcome)
        if self._event_bus is not None:
            self._event_bus.publish(event)
        if self._on_event is not None:
            self._on_event(event)

        return ExecutionResult(
            plan_id=plan_id,
            incident_id=incident_id,
            outcome=outcome,
            failing_checks_after=failing_after,
            error=apply_error,
        )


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
