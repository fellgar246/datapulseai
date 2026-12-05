"""Evaluate configured rules at materialization completion and stage their results."""

import json
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pydantic import ConfigDict, TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import CheckResult, PipelineRun, QualityRule
from datapulse_core.errors import ConfigurationError, InvalidInputError
from datapulse_core.interfaces import TableRef, Warehouse
from datapulse_quality.compiler import SAMPLE_LIMIT, compile_rule
from datapulse_quality.schema import Rule, RuleSet

_SAMPLES = TypeAdapter(
    list[dict[str, Any]], config=ConfigDict(ser_json_inf_nan="null", ser_json_bytes="base64")
)


class QualityRunner:
    """Run configured YAML checks using the caller's materialization transaction."""

    def __init__(self, rule_sets: Iterable[RuleSet] = ()) -> None:
        self._rules: dict[str, list[Rule]] = defaultdict(list[Rule])
        for rule_set in rule_sets:
            for rule in rule_set.rules:
                if rule.id.endswith(".contract"):
                    raise ConfigurationError(
                        f"rule ID {rule.id!r} is reserved for ingestion contracts"
                    )
                self._rules[rule_set.dataset].append(rule)

    def on_pipeline_run_completed(
        self,
        session: Session,
        run: PipelineRun,
        table: TableRef,
        warehouse: Warehouse,
        *,
        as_of: datetime,
    ) -> list[CheckResult]:
        """Stage one result per active rule while the caller holds the run lock."""
        checks: list[CheckResult] = []
        for rule in self._rules.get(table.qualified, ()):
            registered = _register_rule(session, run, rule)
            if registered.is_enabled:
                checks.append(_evaluate(run, table, warehouse, rule, registered, as_of))
        session.add_all(checks)
        return checks


def _register_rule(session: Session, run: PipelineRun, rule: Rule) -> QualityRule:
    latest = session.scalar(
        select(QualityRule)
        .where(QualityRule.rule_key == rule.id)
        .order_by(QualityRule.version.desc())
        .limit(1)
    )
    definition = rule.model_dump(mode="json")
    if latest is not None:
        if latest.origin != "yaml" or latest.dataset_id != run.dataset_id:
            raise ConfigurationError(f"YAML rule ID {rule.id!r} is already registered elsewhere")
        if latest.definition == definition:
            return latest
    registered = QualityRule(
        dataset_id=run.dataset_id,
        rule_key=rule.id,
        version=latest.version + 1 if latest is not None else 1,
        origin="yaml",
        rule_type=rule.type,
        severity=rule.severity,
        definition=definition,
        is_enabled=latest.is_enabled if latest is not None else True,
    )
    session.add(registered)
    session.flush()
    return registered


def _evaluate(
    run: PipelineRun,
    table: TableRef,
    warehouse: Warehouse,
    rule: Rule,
    registered: QualityRule,
    as_of: datetime,
) -> CheckResult:
    check = CheckResult(
        rule_id=registered.id,
        pipeline_run_id=run.id,
        dataset_id=run.dataset_id,
        severity=rule.severity,
    )
    try:
        compiled = compile_rule(
            table, rule, dialect=warehouse.dialect, as_of=as_of, parameters={"date": as_of.date()}
        )
        check.threshold = compiled.threshold
        observed = compiled.evaluate(warehouse)
        sample = _SAMPLES.dump_json(observed.failing_rows[:SAMPLE_LIMIT], fallback=str)
        check.failing_rows = json.loads(sample)
        check.observed_value = observed.observed_value
        check.status = "passed" if observed.passed else "failed"
    except Exception as exc:
        check.status = "error"
        # Warehouse exceptions may contain row values or authored SQL.
        check.message = exc.message if isinstance(exc, InvalidInputError) else type(exc).__name__
    return check
