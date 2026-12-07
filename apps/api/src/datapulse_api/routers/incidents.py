"""Read incidents, linked signals, proposed plans and timeline entries."""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, paginate
from datapulse_api.read_models import (
    AnomalyRead,
    CheckRead,
    IncidentDetail,
    IncidentEventRead,
    IncidentRead,
    PlanSummary,
)
from datapulse_api.routers._read import ReadPage
from datapulse_api.routers.anomalies import anomaly_statement
from datapulse_api.routers.checks import check_statement
from datapulse_core.db.tables import Anomaly, CheckResult, Incident, IncidentEvent, RemediationPlan
from datapulse_core.errors import NotFoundError
from datapulse_core.models import IncidentStatus, Severity

router = APIRouter(
    prefix="/incidents", tags=["incidents"], dependencies=[Depends(require_role("viewer"))]
)


def _find_incident(session: Session, key: UUID) -> Incident:
    incident = session.get(Incident, key)
    if incident is None:
        raise NotFoundError("incident not found", context={"incident_id": str(key)})
    return incident


@router.get("")
def list_incidents(
    session: DbSession,
    params: ReadPage,
    status: IncidentStatus | None = None,
    severity: Severity | None = None,
) -> Page[IncidentRead]:
    key = Incident.id.label("id")
    statement = select(key, Incident)
    if status is not None:
        statement = statement.where(Incident.status == status)
    if severity is not None:
        statement = statement.where(Incident.severity == severity)
    return paginate(session, statement, key=key, params=params, descending=True).map(
        lambda row: IncidentRead.model_validate(row.Incident)
    )


@router.get("/{id}")
def get_incident(id: UUID, session: DbSession) -> IncidentDetail:
    incident = _find_incident(session, id)
    checks = session.execute(
        check_statement().where(CheckResult.incident_id == id).order_by(CheckResult.id.desc())
    )
    anomalies = session.execute(
        anomaly_statement().where(Anomaly.incident_id == id).order_by(Anomaly.id.desc())
    )
    plans = session.scalars(
        select(RemediationPlan)
        .where(RemediationPlan.incident_id == id)
        .order_by(RemediationPlan.id.desc())
    )
    return IncidentDetail(
        **IncidentRead.model_validate(incident).model_dump(),
        hypothesis=incident.hypothesis,
        checks=[CheckRead.model_validate(row) for row in checks],
        anomalies=[AnomalyRead.model_validate(row) for row in anomalies],
        plans=[PlanSummary.model_validate(plan) for plan in plans],
    )


@router.get("/{id}/events")
def get_incident_events(id: UUID, session: DbSession, params: ReadPage) -> Page[IncidentEventRead]:
    _find_incident(session, id)
    key = IncidentEvent.id.label("id")
    timestamp = IncidentEvent.created_at.label("created_at")
    statement = select(key, timestamp, IncidentEvent).where(IncidentEvent.incident_id == id)
    return paginate(session, statement, key=key, timestamp=timestamp, params=params).map(
        lambda row: IncidentEventRead.model_validate(row.IncidentEvent)
    )
