"""Match incident signals through the persisted relation dependencies."""

from collections import defaultdict
from collections.abc import Mapping, Set
from dataclasses import dataclass

from sqlalchemy import func, select, union
from sqlalchemy.orm import Session, aliased

from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    LineageEdge,
    LineageNode,
    PipelineRun,
)


@dataclass(frozen=True, slots=True)
class LineageMatch:
    incident: Incident
    promote_root: bool = False


def match_lineage(
    session: Session, run: PipelineRun, dataset: str, window_ticks: int
) -> LineageMatch | None:
    """Find an active incident connected by recent evidence on a signaled ancestor."""
    # Serialize decisions across datasets, after each caller has locked its own dataset.
    # The next transaction sees incident links committed by the preceding decision.
    session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended("datapulse.incidents", 0)))
    )
    upstream_node = aliased(LineageNode)
    downstream_node = aliased(LineageNode)
    parents: dict[str, set[str]] = defaultdict(set)
    children: dict[str, set[str]] = defaultdict(set)
    for parent, child in session.execute(
        select(upstream_node.node_id, downstream_node.node_id)
        .select_from(LineageEdge)
        .join(upstream_node, upstream_node.id == LineageEdge.upstream_id)
        .join(downstream_node, downstream_node.id == LineageEdge.downstream_id)
        .where(upstream_node.kind != "column", downstream_node.kind != "column")
    ):
        parents[child].add(parent)
        children[parent].add(child)

    upstream = _reachable(parents, dataset)
    downstream = _reachable(children, dataset)
    if upstream == downstream == {dataset}:
        return None
    # Clockless materializations can still correlate within the same orchestration run.
    in_window = (
        PipelineRun.tick.between(run.tick - window_ticks, run.tick + window_ticks)
        if run.tick is not None
        else PipelineRun.external_run_id == run.external_run_id
    )
    recent = union(
        select(Anomaly.incident_id, Dataset.node_id)
        .select_from(Anomaly)
        .join(Dataset, Dataset.id == Anomaly.dataset_id)
        .join(PipelineRun, PipelineRun.id == Anomaly.last_run_id)
        .where(Anomaly.incident_id.is_not(None), in_window),
        select(CheckResult.incident_id, Dataset.node_id)
        .select_from(CheckResult)
        .join(Dataset, Dataset.id == CheckResult.dataset_id)
        .join(PipelineRun, PipelineRun.id == CheckResult.pipeline_run_id)
        .where(CheckResult.incident_id.is_not(None), in_window),
    ).subquery()
    matches: list[tuple[int, LineageMatch]] = []
    for incident, evidence in session.execute(
        select(Incident, recent.c.node_id)
        .join(recent, recent.c.incident_id == Incident.id)
        .where(Incident.status != "resolved", recent.c.node_id.in_(upstream | downstream))
        .order_by(Incident.detected_at, Incident.id, recent.c.node_id)
        .with_for_update(of=Incident)
        .execution_options(populate_existing=True)
    ):
        root = incident.candidate_root_node
        if evidence in upstream:
            ranking_node = root if root in upstream else evidence
            matches.append((len(_reachable(parents, ranking_node)), LineageMatch(incident)))
        elif root in downstream and root not in upstream and incident.hypothesis is None:
            matches.append((len(upstream), LineageMatch(incident, promote_root=True)))
    return min(matches, key=lambda match: match[0], default=(0, None))[1]


def _reachable(neighbors: Mapping[str, Set[str]], start: str) -> set[str]:
    reached = {start}
    pending = [start]
    while pending:
        new = neighbors.get(pending.pop(), set()) - reached
        reached.update(new)
        pending.extend(new)
    return reached
