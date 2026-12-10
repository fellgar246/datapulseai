from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    LineageEdge,
    LineageNode,
    PipelineRun,
    QualityRule,
)
from datapulse_core.errors import InvalidTransitionError, NotFoundError
from datapulse_core.ids import new_id
from datapulse_core.incidents.service import IncidentService
from datapulse_core.models import Severity
from datapulse_core.testing.postgres import Database

pytestmark = pytest.mark.integration
START = datetime(2026, 1, 5, tzinfo=UTC)


def _dataset(session: Session, name: str, *, layer: str = "raw") -> UUID:
    dataset = Dataset(node_id=f"{layer}.{name}", layer=layer, name=name)
    session.add(dataset)
    session.flush()
    return dataset.id


def _run(session: Session, dataset_id: UUID, key: str, *, tick: int | None = None) -> PipelineRun:
    run = PipelineRun(
        dataset_id=dataset_id,
        asset_key=key,
        external_run_id=key,
        tick=tick,
        started_at=START,
        finished_at=START,
        status="succeeded",
    )
    session.add(run)
    session.flush()
    return run


def _anomaly(session: Session, run: PipelineRun, severity: Severity) -> Anomaly:
    anomaly = Anomaly(
        dataset_id=run.dataset_id,
        first_run_id=run.id,
        last_run_id=run.id,
        severity=severity,
        kind="null_rate",
        detector="robust_z",
        score=5,
        threshold=3,
        reference_window={},
        explanation="Null rate rose to 35%.",
    )
    session.add(anomaly)
    session.flush()
    return anomaly


def _timeline(session: Session, incident_id: UUID) -> list[IncidentEvent]:
    return list(
        session.scalars(
            select(IncidentEvent)
            .where(IncidentEvent.incident_id == incident_id)
            .order_by(IncidentEvent.created_at, IncidentEvent.id)
        )
    )


def _dependencies(session: Session, *edges: tuple[str, str]) -> None:
    nodes = {}
    for node_id in {node for edge in edges for node in edge}:
        layer = node_id.partition(".")[0]
        nodes[node_id] = LineageNode(
            node_id=node_id, layer=layer, kind="source" if layer == "source" else "table"
        )
    session.add_all(nodes.values())
    session.flush()
    session.add_all(
        LineageEdge(upstream_id=nodes[a].id, downstream_id=nodes[b].id, origin="dbt")
        for a, b in edges
    )


def _record_signal(
    session: Session, service: IncidentService, dataset_id: UUID, tick: int, severity: Severity
) -> Incident:
    run = _run(session, dataset_id, f"grouping-{dataset_id}-{tick}", tick=tick)
    signal = _anomaly(session, run, severity)
    incident = service.record_run_signals(session, run)
    assert incident is not None
    assert signal.incident_id == incident.id
    return incident


def test_existing_dataset_links_drive_grouping_through_resolution(migrated: Database) -> None:
    pipeline = migrated.engine_for("datapulse_pipeline")
    api = migrated.engine_for("datapulse_api")
    service = IncidentService()
    try:
        with Session(pipeline) as session, session.begin():
            orders = _dataset(session, "incident_service_orders")
            payments = _dataset(session, "incident_service_payments")
            run = _run(session, orders, "incident-orders-first")
            low = _anomaly(session, run, "low")
            assert service.record_run_signals(session, run) is None
            assert low.incident_id is None
            medium = _anomaly(session, run, "medium")
            orders_incident = service.record_run_signals(session, run)
            assert orders_incident is not None
            orders_id = orders_incident.id
            assert orders_incident.status == "open"
            assert orders_incident.severity == "medium"
            assert medium.incident_id == orders_id
            assert service.record_run_signals(session, run) is None

            pay_run = _run(session, payments, "incident-payments-first")
            pay_signal = _anomaly(session, pay_run, "high")
            pay_incident = service.record_run_signals(session, pay_run)
            assert pay_incident is not None
            assert pay_signal.incident_id == pay_incident.id != orders_id

        with Session(api) as session, session.begin():
            session.get_one(
                Incident, orders_id
            ).candidate_root_node = "raw.incident_service_payments"
            service.transition(
                session, orders_id, "triaging", actor_type="system", actor="triage-dispatch"
            )

        with Session(pipeline) as session, session.begin():
            run = _run(session, orders, "incident-orders-repeat")
            urgent = _anomaly(session, run, "critical")
            attached = service.record_run_signals(session, run)
            assert attached is not None
            assert urgent.incident_id == attached.id == orders_id
            assert attached.severity == "critical"
            assert attached.status == "triaging"
            assert attached.candidate_root_node == "raw.incident_service_payments"
            assert service.record_run_signals(session, run) is None

        with Session(api) as session, session.begin():
            with pytest.raises(InvalidTransitionError):
                service.transition(
                    session, orders_id, "resolved", actor_type="human", actor="reviewer"
                )
            resolved = service.transition(
                session,
                orders_id,
                "resolved",
                actor_type="agent",
                actor="triage",
                payload={"decision": "dismiss", "reason": "Verified recovery"},
            )
            opened, triaged, escalated, closed = _timeline(session, orders_id)
            assert (opened.event_type, opened.actor_type, opened.actor, opened.to_status) == (
                "incident.opened",
                "system",
                "pipeline",
                "open",
            )
            assert triaged.event_type == "incident.status_changed"
            assert (triaged.from_status, triaged.to_status) == ("open", "triaging")
            assert escalated.event_type == "incident.signal_attached"
            assert escalated.payload["previous_incident_severity"] == "medium"
            assert escalated.payload["incident_severity"] == "critical"
            assert closed.event_type == "incident.status_changed"
            assert (closed.from_status, closed.to_status) == ("triaging", "resolved")
            assert closed.actor == "triage"
            assert closed.actor_type == "agent"
            assert closed.payload == {"decision": "dismiss", "reason": "Verified recovery"}
            assert resolved.resolved_at == closed.created_at

        with Session(pipeline) as session, session.begin():
            run = _run(session, orders, "incident-orders-later")
            _anomaly(session, run, "high")
            later = service.record_run_signals(session, run)
            assert later is not None
            assert later.id != orders_id
            assert later.status == "open"
    finally:
        api.dispose()
        pipeline.dispose()


@pytest.mark.parametrize("across_lineage", [False, True])
def test_simultaneous_runs_open_only_one_incident(migrated: Database, across_lineage: bool) -> None:
    pipeline = migrated.engine_for("datapulse_pipeline")
    start = Barrier(2)

    def register(run_id: UUID) -> UUID:
        with Session(pipeline) as session, session.begin():
            run = session.get_one(PipelineRun, run_id)
            start.wait(timeout=10)
            incident = IncidentService().record_run_signals(session, run)
            assert incident is not None
            return incident.id

    try:
        with Session(pipeline) as session, session.begin():
            name = "concurrent_lineage" if across_lineage else "concurrent_dataset"
            upstream = _dataset(session, name)
            downstream = upstream
            if across_lineage:
                downstream = _dataset(session, name, layer="staging")
                _dependencies(session, (f"raw.{name}", f"staging.{name}"))
            runs = [
                _run(session, upstream, f"{name}-1"),
                _run(session, downstream, f"{name}-2"),
            ]
            runs[1].external_run_id = runs[0].external_run_id
            run_ids = [run.id for run in runs]
            for run in runs:
                _anomaly(session, run, "high")

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(register, run_ids)
        assert first == second
        with Session(pipeline) as session:
            assert session.get_one(Incident, first).candidate_root_node == f"raw.{name}"
            assert [event.event_type for event in _timeline(session, first)] == [
                "incident.opened",
                "incident.signal_attached",
            ]
    finally:
        pipeline.dispose()


def test_lineage_groups_only_through_ancestors_with_recent_signals(migrated: Database) -> None:
    pipeline = migrated.engine_for("datapulse_pipeline")
    service = IncidentService(group_window_ticks=2)
    try:
        with Session(pipeline) as session, session.begin():
            orders = _dataset(session, "group_window_orders")
            staging = _dataset(session, "group_window_orders", layer="staging")
            mart = _dataset(session, "group_window_revenue", layer="marts")
            late = _dataset(session, "group_window_late", layer="marts")
            sibling = _dataset(session, "group_window_sibling")
            _dependencies(
                session,
                ("source.group_window_orders", "raw.group_window_orders"),
                ("source.group_window_orders", "raw.group_window_sibling"),
                ("raw.group_window_orders", "staging.group_window_orders"),
                ("staging.group_window_orders", "marts.group_window_revenue"),
                ("raw.group_window_orders", "marts.group_window_late"),
            )

            main = _record_signal(session, service, orders, 30, "high")
            assert _record_signal(session, service, staging, 32, "medium").id == main.id
            # The intermediate node saw the fault within two ticks, even after the root aged out.
            assert _record_signal(session, service, mart, 34, "critical").id == main.id
            assert _record_signal(session, service, late, 33, "medium").id != main.id
            assert _record_signal(session, service, sibling, 31, "high").id != main.id

            assert main.candidate_root_node == "raw.group_window_orders"
            assert main.severity == "critical"
            assert [event.payload["dataset"] for event in _timeline(session, main.id)] == [
                "raw.group_window_orders",
                "staging.group_window_orders",
                "marts.group_window_revenue",
            ]
    finally:
        pipeline.dispose()


def test_late_upstream_signal_promotes_the_candidate_root(migrated: Database) -> None:
    pipeline = migrated.engine_for("datapulse_pipeline")
    service = IncidentService()
    try:
        with Session(pipeline) as session, session.begin():
            upstream = _dataset(session, "group_late_orders")
            downstream = _dataset(session, "group_late_orders", layer="staging")
            _dependencies(session, ("raw.group_late_orders", "staging.group_late_orders"))
            opened = _record_signal(session, service, downstream, 40, "medium")
            incident_id = opened.id
            assert opened.candidate_root_node == "staging.group_late_orders"

        with Session(pipeline) as session, session.begin():
            attached = _record_signal(session, service, upstream, 41, "high")
            assert attached.id == incident_id
            assert attached.candidate_root_node == "raw.group_late_orders"
            opened_event, attached_event = _timeline(session, incident_id)
            assert opened_event.event_type == "incident.opened"
            assert attached_event.event_type == "incident.signal_attached"
            assert attached_event.payload["previous_candidate_root"] == "staging.group_late_orders"
            assert attached_event.payload["candidate_root"] == "raw.group_late_orders"
    finally:
        pipeline.dispose()


def test_only_failed_checks_at_or_above_the_threshold_open_an_incident(migrated: Database) -> None:
    pipeline = migrated.engine_for("datapulse_pipeline")
    service = IncidentService("high")
    try:
        with Session(pipeline) as session, session.begin():
            dataset_id = _dataset(session, "incident_service_checks")
            run = _run(session, dataset_id, "incident-checks")
            results = []
            for index, (status, severity) in enumerate(
                [
                    ("failed", "medium"),
                    ("passed", "critical"),
                    ("error", "critical"),
                    ("failed", "high"),
                ]
            ):
                rule = QualityRule(
                    dataset_id=dataset_id,
                    rule_key=f"incident_service_check_{index}",
                    origin="yaml",
                    rule_type="not_null",
                    severity=severity,
                    definition={},
                )
                session.add(rule)
                session.flush()
                results.append(
                    CheckResult(
                        dataset_id=dataset_id,
                        pipeline_run_id=run.id,
                        rule_id=rule.id,
                        status=status,
                        severity=severity,
                    )
                )
            session.add_all(results[:-1])
            assert service.record_run_signals(session, run) is None
            session.add(results[-1])

            incident = service.record_run_signals(session, run)

            assert incident is not None
            assert incident.severity == "high"
            assert [result.incident_id for result in results] == [None, None, None, incident.id]
            [opened] = _timeline(session, incident.id)
            assert opened.payload["signal_type"] == "check_result"
            assert opened.payload["signal_id"] == str(results[-1].id)
    finally:
        pipeline.dispose()


def test_unknown_incident_cannot_transition(migrated: Database) -> None:
    api = migrated.engine_for("datapulse_api")
    try:
        with Session(api) as session, pytest.raises(NotFoundError, match="incident not found"):
            IncidentService().transition(
                session, new_id(), "triaging", actor_type="system", actor="triage"
            )
    finally:
        api.dispose()


def test_rollback_discards_the_incident_link_and_timeline_together(migrated: Database) -> None:
    pipeline = migrated.engine_for("datapulse_pipeline")
    try:
        with Session(pipeline) as session, session.begin():
            dataset = _dataset(session, "incident_service_rollback")
            run = _run(session, dataset, "incident-rollback")
            signal = _anomaly(session, run, "high")
            run_id, signal_id = run.id, signal.id

        with Session(pipeline) as session:
            incident = IncidentService().record_run_signals(
                session, session.get_one(PipelineRun, run_id)
            )
            assert incident is not None
            incident_id = incident.id
            assert len(_timeline(session, incident_id)) == 1
            session.rollback()

        with Session(pipeline) as session:
            assert session.get_one(Anomaly, signal_id).incident_id is None
            assert session.get(Incident, incident_id) is None
            assert _timeline(session, incident_id) == []
    finally:
        pipeline.dispose()
