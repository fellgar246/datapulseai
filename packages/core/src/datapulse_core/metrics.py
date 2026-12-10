"""Prometheus counters and gauges derived from committed metadata."""

from collections.abc import Iterable
from threading import Lock
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    PipelineRun,
    QualityRule,
)
from datapulse_core.models import Severity, literal_values

__all__ = ["GuardrailRule", "record_guardrail_violation", "render_metrics"]

_LABEL_ESCAPES = str.maketrans({"\\": "\\\\", "\n": "\\n", '"': '\\"'})
GuardrailRule = Literal["cost", "function", "limit", "plan", "schema", "statement", "timeout"]
_guardrail_counts = dict.fromkeys(literal_values(GuardrailRule), 0)
_guardrail_lock = Lock()


def record_guardrail_violation(rule: GuardrailRule) -> None:
    """Increment the process-local counter for a SQL guardrail rejection."""
    with _guardrail_lock:
        _guardrail_counts[rule] += 1


def render_metrics(session: Session) -> str:
    """Collect the persisted totals and render one Prometheus text scrape."""
    run_labels = Dataset.node_id, PipelineRun.status
    runs = session.execute(
        select(*run_labels, func.count())
        .join(Dataset, Dataset.id == PipelineRun.dataset_id)
        .where(PipelineRun.status.in_(("succeeded", "failed")))
        .group_by(*run_labels)
        .order_by(*run_labels)
    )

    check_labels = Dataset.node_id, QualityRule.rule_type, CheckResult.status, CheckResult.severity
    checks = session.execute(
        select(*check_labels, func.count())
        .join(Dataset, Dataset.id == CheckResult.dataset_id)
        .join(QualityRule, QualityRule.id == CheckResult.rule_id)
        .group_by(*check_labels)
        .order_by(*check_labels)
    )

    anomaly_labels = Dataset.node_id, Anomaly.kind
    anomalies = session.execute(
        select(*anomaly_labels, func.count())
        .join(Dataset, Dataset.id == Anomaly.dataset_id)
        .group_by(*anomaly_labels)
        .order_by(*anomaly_labels)
    )

    incidents = dict.fromkeys(literal_values(Severity), 0)
    for severity, count in session.execute(
        select(Incident.severity, func.count())
        .where(Incident.status != "resolved")
        .group_by(Incident.severity)
    ):
        incidents[severity] = count

    with _guardrail_lock:
        guardrails = tuple(_guardrail_counts.items())

    lines = [
        *_metric(
            "datapulse_pipeline_runs_total",
            "counter",
            "Completed pipeline runs.",
            ("dataset", "status"),
            (((dataset, status), count) for dataset, status, count in runs),
        ),
        *_metric(
            "datapulse_checks_total",
            "counter",
            "Recorded quality check results.",
            ("dataset", "rule_type", "status", "severity"),
            (
                ((dataset, rule_type, status, severity), count)
                for dataset, rule_type, status, severity, count in checks
            ),
        ),
        *_metric(
            "datapulse_anomalies_total",
            "counter",
            "Recorded anomaly episodes.",
            ("dataset", "kind"),
            (((dataset, kind), count) for dataset, kind, count in anomalies),
        ),
        *_metric(
            "datapulse_incidents_open",
            "gauge",
            "Unresolved incidents.",
            ("severity",),
            (((severity,), count) for severity, count in incidents.items()),
        ),
        *_metric(
            "datapulse_guardrail_violations_total",
            "counter",
            "Agent SQL guardrail rejections in this process.",
            ("rule",),
            (((rule,), count) for rule, count in guardrails),
        ),
    ]
    return "\n".join(lines) + "\n"


def _metric(
    name: str,
    kind: Literal["counter", "gauge"],
    description: str,
    labels: tuple[str, ...],
    samples: Iterable[tuple[tuple[str, ...], int]],
) -> Iterable[str]:
    yield f"# HELP {name} {description}"
    yield f"# TYPE {name} {kind}"
    for values, count in samples:
        series = ",".join(
            f'{label}="{value.translate(_LABEL_ESCAPES)}"'
            for label, value in zip(labels, values, strict=True)
        )
        yield f"{name}{{{series}}} {count}"
