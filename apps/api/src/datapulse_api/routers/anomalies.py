"""Read detected anomaly episodes."""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime
from sqlalchemy import Select, select

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, paginate
from datapulse_api.read_models import AnomalyRead
from datapulse_api.routers._read import ReadPage, dataset_match
from datapulse_core.db.tables import Anomaly, Dataset
from datapulse_core.models import AnomalyKind

router = APIRouter(
    prefix="/anomalies", tags=["anomalies"], dependencies=[Depends(require_role("viewer"))]
)


def anomaly_statement() -> Select[*tuple[Any, ...]]:
    return select(*Anomaly.__table__.columns, Dataset.node_id.label("dataset")).join(
        Dataset, Dataset.id == Anomaly.dataset_id
    )


@router.get("")
def list_anomalies(
    session: DbSession,
    params: ReadPage,
    dataset: str | None = None,
    kind: AnomalyKind | None = None,
    since: AwareDatetime | None = None,
) -> Page[AnomalyRead]:
    statement = anomaly_statement()
    if dataset is not None:
        statement = statement.where(dataset_match(dataset))
    if kind is not None:
        statement = statement.where(Anomaly.kind == kind)
    if since is not None:
        statement = statement.where(Anomaly.created_at >= since)
    return paginate(
        session, statement, key=Anomaly.id.label("id"), params=params, descending=True
    ).map(AnomalyRead.model_validate)
