"""Generate and index Markdown postmortems when incidents transition to `resolved`."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    RemediationPlan,
)
from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_rag.indexer import DocumentIndexer, DocumentInput, IndexResult

__all__ = [
    "PostmortemResult",
    "generate_and_index_postmortem",
    "render_postmortem_markdown",
]

_DEFAULT_PREVENTIVE_ACTIONS: dict[str, tuple[str, ...]] = {
    "schema_change": (
        "Add pre-ingestion schema contract checks for column names and types.",
        "Require producer deprecation notices before renaming or dropping columns.",
    ),
    "late_data": (
        "Add early-warning freshness monitors on upstream landing tables.",
        "Configure idempotent lookback windows so delayed batches self-heal.",
    ),
    "duplicate_ingestion": (
        "Deduplicate raw batches on `(primary_key, updated_at)` during loading.",
        "Commit ingestion watermarks atomically with batch writes.",
    ),
    "upstream_bug": (
        "Enforce source-level contract checks and cross-table reconciliation rules.",
        "Add canary validation before upstream service rollouts.",
    ),
    "transform_logic": (
        "Enforce composite grain uniqueness and row-count reconciliation tests in dbt CI.",
        "Require peer review on SQL join modifications in critical marts.",
    ),
    "missing_partition": (
        "Add completeness checks asserting every expected market/date partition is present.",
        "Alert when upstream exports emit zero rows for an active segment.",
    ),
    "distribution_shift": (
        "Document expected value ranges and segment baselines in data contracts.",
        "Pair distribution monitors with cross-table reconciliation checks.",
    ),
}


@dataclass(frozen=True, slots=True)
class PostmortemResult:
    """Generated postmortem Markdown and its knowledge-base index result."""

    incident_id: UUID
    incident_number: int
    source_path: str
    file_path: Path | None
    markdown: str
    index_result: IndexResult


def render_postmortem_markdown(
    incident: Incident,
    events: Sequence[IncidentEvent],
    plans: Sequence[RemediationPlan],
    affected_datasets: Sequence[str],
    *,
    preventive_actions: Sequence[str] | None = None,
) -> str:
    """Render a structured Markdown postmortem with all required sections."""
    inc_code = f"INC-{incident.number:04d}"
    hypothesis: Mapping[str, Any] = incident.hypothesis or {}
    root_node = str(hypothesis.get("root_node") or incident.candidate_root_node or "unknown")
    category = str(hypothesis.get("category") or incident.root_cause_category or "unknown")
    resolved_at = incident.resolved_at
    duration = (
        f"{int((resolved_at - incident.detected_at).total_seconds())}s"
        if resolved_at is not None
        else "unknown"
    )

    lines = [
        f"# Postmortem: {inc_code} — {incident.title}",
        "",
        "## Summary",
        "",
        f"- **Incident:** `{inc_code}` (`{incident.id}`)",
        f"- **Severity:** `{incident.severity}`",
        f"- **Status:** `{incident.status}`",
        f"- **Root cause node:** `{root_node}`",
        f"- **Category:** `{category}`",
        f"- **Detected at:** `{incident.detected_at.isoformat()}`",
        f"- **Resolved at:** `{resolved_at.isoformat() if resolved_at else 'unknown'}`",
        f"- **Time to resolve:** `{duration}`",
        "",
        "## Timeline",
        "",
    ]

    if events:
        for ev in events:
            transition = (
                f" ({ev.from_status} -> {ev.to_status})" if ev.from_status or ev.to_status else ""
            )
            lines.append(
                f"- `{ev.created_at.isoformat()}` — `{ev.event_type}`{transition} "
                f"by `{ev.actor_type}:{ev.actor}`"
            )
    else:
        lines.append("- No timeline events recorded.")

    lines.extend(["", "## Root Cause", ""])
    explanation = str(hypothesis.get("explanation") or "").strip()
    if explanation:
        lines.append(explanation)
    else:
        lines.append(f"Root cause attributed to `{root_node}` (`{category}`).")
    confidence = hypothesis.get("confidence")
    if isinstance(confidence, (int, float)):
        lines.extend(["", f"- **Confidence:** `{confidence:.2f}`"])
    raw_evidence = hypothesis.get("evidence")
    if isinstance(raw_evidence, list):
        ev_items = [
            cast(Mapping[str, Any], item)
            for item in cast(list[object], raw_evidence)
            if isinstance(item, dict)
        ]
        if ev_items:
            lines.extend(["", "### Supporting Evidence", ""])
            for item in ev_items:
                kind = str(item.get("kind") or "evidence")
                summary = str(item.get("summary") or "").strip()
                lines.append(f"- `[{kind}]` {summary}")

    lines.extend(["", "## Remediation", ""])
    if plans:
        for plan in plans:
            targets = ", ".join(f"`{t}`" for t in plan.target_nodes) or "none"
            lines.append(
                f"- **PLAN-{plan.number:04d}** (`{plan.action}`, status=`{plan.status}`, "
                f"risk=`{plan.risk}`, targets: {targets}): {plan.rationale}"
            )
    else:
        lines.append("- Incident was resolved without an automated remediation plan.")

    lines.extend(["", "## Impact (Blast Radius)", ""])
    unique_datasets = sorted(set(affected_datasets))
    if unique_datasets:
        for dataset in unique_datasets:
            lines.append(f"- `{dataset}`")
    else:
        lines.append(f"- `{root_node}`")

    lines.extend(["", "## Preventive Actions", ""])
    actions = (
        list(preventive_actions)
        if preventive_actions is not None
        else list(
            _DEFAULT_PREVENTIVE_ACTIONS.get(
                category,
                ("Add automated regression checks covering this failure mode.",),
            )
        )
    )
    for action in actions:
        lines.append(f"- {action}")

    return "\n".join(lines) + "\n"


def generate_and_index_postmortem(
    session: Session,
    indexer: DocumentIndexer,
    incident_id: UUID,
    *,
    output_dir: Path | None = None,
    base_dir: Path | None = None,
    preventive_actions: Sequence[str] | None = None,
) -> PostmortemResult:
    """Generate a Markdown postmortem for a resolved incident and index it as `postmortem`."""
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
    if incident.status != "resolved":
        raise InvalidInputError(
            "postmortem generation requires a resolved incident",
            context={"incident_id": str(incident_id), "status": incident.status},
        )

    events = list(
        session.scalars(
            select(IncidentEvent)
            .where(IncidentEvent.incident_id == incident_id)
            .order_by(IncidentEvent.created_at, IncidentEvent.id)
        ).all()
    )
    plans = list(
        session.scalars(
            select(RemediationPlan)
            .where(RemediationPlan.incident_id == incident_id)
            .order_by(RemediationPlan.created_at, RemediationPlan.id)
        ).all()
    )

    affected: set[str] = set()
    if incident.candidate_root_node:
        affected.add(incident.candidate_root_node)
    for node_id in session.scalars(
        select(Dataset.node_id)
        .join(Anomaly, Anomaly.dataset_id == Dataset.id)
        .where(Anomaly.incident_id == incident_id)
    ):
        affected.add(node_id)
    for node_id in session.scalars(
        select(Dataset.node_id)
        .join(CheckResult, CheckResult.dataset_id == Dataset.id)
        .where(CheckResult.incident_id == incident_id)
    ):
        affected.add(node_id)
    for plan in plans:
        affected.update(plan.target_nodes)

    markdown = render_postmortem_markdown(
        incident,
        events,
        plans,
        sorted(affected),
        preventive_actions=preventive_actions,
    )

    filename = f"inc-{incident.number:04d}.md"
    file_path: Path | None = None
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        file_path = output_dir / filename
        file_path.write_text(markdown, encoding="utf-8")
        source_path = (
            file_path.relative_to(base_dir).as_posix()
            if base_dir is not None
            else f"knowledge/postmortems/{filename}"
        )
    else:
        source_path = f"knowledge/postmortems/{filename}"

    published_at = incident.resolved_at or datetime.now(UTC)
    index_result = indexer.index_document(
        session,
        DocumentInput(
            source_path=source_path,
            title=f"Postmortem INC-{incident.number:04d}: {incident.title}",
            content=markdown,
            doc_type="postmortem",
            dataset_node_id=incident.candidate_root_node,
            incident_id=incident.id,
            published_at=published_at,
            details={
                "incident_number": incident.number,
                "root_cause_category": incident.root_cause_category,
                "affected_datasets": sorted(affected),
            },
        ),
    )

    return PostmortemResult(
        incident_id=incident.id,
        incident_number=incident.number,
        source_path=source_path,
        file_path=file_path,
        markdown=markdown,
        index_result=index_result,
    )
