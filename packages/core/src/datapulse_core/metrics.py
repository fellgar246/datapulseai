"""Prometheus counters, gauges, and histograms derived from committed metadata and runtime."""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from threading import Lock
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import (
    AgentRun,
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    PipelineRun,
    QualityRule,
)
from datapulse_core.models import Severity, literal_values

__all__ = [
    "GuardrailRule",
    "observe_http_request",
    "observe_mttd_ticks",
    "record_guardrail_violation",
    "render_metrics",
]

_LABEL_ESCAPES = str.maketrans({"\\": "\\\\", "\n": "\\n", '"': '\\"'})
GuardrailRule = Literal["cost", "function", "limit", "plan", "schema", "statement", "timeout"]

_MTTD_BUCKETS = (1.0, 2.0, 5.0, 10.0, 24.0)
_MTTR_BUCKETS = (60.0, 300.0, 900.0, 1800.0, 3600.0, 14400.0)
_AGENT_RUN_BUCKETS = (1.0, 5.0, 15.0, 30.0, 60.0, 120.0)
_HTTP_BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)

_guardrail_counts = dict.fromkeys(literal_values(GuardrailRule), 0)
_guardrail_lock = Lock()

_http_lock = Lock()
_http_observations: dict[tuple[str, str, str], list[float]] = defaultdict(list)

_mttd_lock = Lock()
_mttd_observations: list[float] = []


def record_guardrail_violation(rule: GuardrailRule) -> None:
    """Increment the process-local counter for a SQL guardrail rejection."""
    with _guardrail_lock:
        _guardrail_counts[rule] += 1


def observe_http_request(route: str, method: str, status: int, duration_seconds: float) -> None:
    """Record one HTTP request latency sample for Prometheus histogram export."""
    key = (route, method.upper(), str(status))
    with _http_lock:
        _http_observations[key].append(max(0.0, float(duration_seconds)))


def observe_mttd_ticks(ticks: float) -> None:
    """Record a Mean Time To Detect observation in simulator ticks."""
    with _mttd_lock:
        _mttd_observations.append(max(0.0, float(ticks)))


def render_metrics(session: Session) -> str:
    """Collect all §7.9 metrics from persisted metadata and runtime observations."""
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

    resolved_incidents = session.execute(
        select(Incident.detected_at, Incident.resolved_at).where(
            Incident.status == "resolved", Incident.resolved_at.is_not(None)
        )
    ).all()
    mttr_samples = [
        max(0.0, (resolved_at - detected_at).total_seconds())
        for detected_at, resolved_at in resolved_incidents
        if resolved_at is not None
    ]

    agent_run_rows = session.execute(
        select(
            AgentRun.agent,
            AgentRun.model,
            AgentRun.outcome,
            AgentRun.input_tokens,
            AgentRun.output_tokens,
            AgentRun.cost_usd,
            AgentRun.started_at,
            AgentRun.finished_at,
        )
    ).all()

    agent_outcome_counts: dict[tuple[str, str], int] = defaultdict(int)
    agent_token_totals: dict[tuple[str, str, str], int] = defaultdict(int)
    agent_cost_totals: dict[tuple[str, str], float] = defaultdict(float)
    agent_durations: dict[tuple[str], list[float]] = defaultdict(list)

    for agent, model, outcome, in_tok, out_tok, cost, started_at, finished_at in agent_run_rows:
        if outcome:
            agent_outcome_counts[(str(agent), str(outcome))] += 1
        agent_token_totals[(str(agent), str(model), "input")] += int(in_tok or 0)
        agent_token_totals[(str(agent), str(model), "output")] += int(out_tok or 0)
        agent_cost_totals[(str(agent), str(model))] += float(cost or 0)
        if finished_at is not None:
            agent_durations[(str(agent),)].append(
                max(0.0, (finished_at - started_at).total_seconds())
            )

    with _guardrail_lock:
        guardrails = tuple(_guardrail_counts.items())
    with _mttd_lock:
        mttd_samples = list(_mttd_observations)
    with _http_lock:
        http_samples = {k: list(v) for k, v in _http_observations.items()}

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
        *_histogram(
            "datapulse_incident_mttd_ticks",
            "Incident detection latency in ticks.",
            (),
            _MTTD_BUCKETS,
            {(): mttd_samples},
        ),
        *_histogram(
            "datapulse_incident_mttr_seconds",
            "Incident resolution time in seconds.",
            (),
            _MTTR_BUCKETS,
            {(): mttr_samples},
        ),
        *_metric(
            "datapulse_agent_runs_total",
            "counter",
            "Completed agent runs by agent and outcome.",
            ("agent", "outcome"),
            sorted(agent_outcome_counts.items()),
        ),
        *_metric(
            "datapulse_agent_tokens_total",
            "counter",
            "Tokens consumed by agents.",
            ("agent", "model", "direction"),
            sorted(agent_token_totals.items()),
        ),
        *_metric(
            "datapulse_agent_cost_usd_total",
            "counter",
            "Estimated USD cost of agent LLM calls.",
            ("agent", "model"),
            ((k, round(v, 6)) for k, v in sorted(agent_cost_totals.items())),
        ),
        *_histogram(
            "datapulse_agent_run_seconds",
            "Duration of agent runs in seconds.",
            ("agent",),
            _AGENT_RUN_BUCKETS,
            agent_durations,
        ),
        *_metric(
            "datapulse_guardrail_violations_total",
            "counter",
            "Agent SQL guardrail rejections in this process.",
            ("rule",),
            (((rule,), count) for rule, count in guardrails),
        ),
        *_histogram(
            "datapulse_http_request_seconds",
            "HTTP request latency in seconds.",
            ("route", "method", "status"),
            _HTTP_BUCKETS,
            http_samples,
        ),
    ]
    return "\n".join(lines) + "\n"


def _format_labels(labels: tuple[str, ...], values: tuple[str, ...]) -> str:
    if not labels:
        return ""
    pairs = ",".join(
        f'{label}="{value.translate(_LABEL_ESCAPES)}"'
        for label, value in zip(labels, values, strict=True)
    )
    return f"{{{pairs}}}"


def _metric(
    name: str,
    kind: Literal["counter", "gauge"],
    description: str,
    labels: tuple[str, ...],
    samples: Iterable[tuple[tuple[str, ...], int | float]],
) -> Iterable[str]:
    yield f"# HELP {name} {description}"
    yield f"# TYPE {name} {kind}"
    for values, count in samples:
        yield f"{name}{_format_labels(labels, values)} {count}"


def _histogram(
    name: str,
    description: str,
    labels: tuple[str, ...],
    buckets: Sequence[float],
    series_samples: dict[tuple[str, ...], list[float]],
) -> Iterable[str]:
    yield f"# HELP {name} {description}"
    yield f"# TYPE {name} histogram"
    for label_values, observations in sorted(series_samples.items()):
        for bound in buckets:
            count = sum(1 for v in observations if v <= bound)
            lbl = _format_labels((*labels, "le"), (*label_values, str(bound)))
            yield f"{name}_bucket{lbl} {count}"
        inf_lbl = _format_labels((*labels, "le"), (*label_values, "+Inf"))
        yield f"{name}_bucket{inf_lbl} {len(observations)}"
        base_lbl = _format_labels(labels, label_values)
        yield f"{name}_sum{base_lbl} {sum(observations):.6f}"
        yield f"{name}_count{base_lbl} {len(observations)}"
