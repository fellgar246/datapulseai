"""Read monitored datasets, column metadata and profile history."""

from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime
from sqlalchemy import Select, case, func, or_, select, true
from sqlalchemy.orm import Session

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, paginate
from datapulse_api.read_models import (
    DatasetColumnRead,
    DatasetDetail,
    DatasetLayer,
    DatasetRead,
    ProfileRead,
    ProfileSnapshot,
)
from datapulse_api.routers._read import ReadPage, dataset_match
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    DatasetColumn,
    Incident,
    PipelineRun,
    Profile,
)
from datapulse_core.errors import InvalidInputError, NotFoundError

router = APIRouter(
    prefix="/datasets", tags=["datasets"], dependencies=[Depends(require_role("viewer"))]
)


def _dataset_statement() -> Select[*tuple[Any, ...]]:
    latest = (
        select(
            PipelineRun.id.label("last_run_id"),
            PipelineRun.finished_at.label("last_run_at"),
            PipelineRun.status,
        )
        .where(
            PipelineRun.dataset_id == Dataset.id,
            PipelineRun.status.in_(("succeeded", "failed")),
            PipelineRun.finished_at.is_not(None),
        )
        .order_by(PipelineRun.finished_at.desc(), PipelineRun.id.desc())
        .limit(1)
        .correlate(Dataset)
        .lateral()
    )
    freshness = (
        select(Profile.value)
        .where(
            Profile.pipeline_run_id == latest.c.last_run_id,
            Profile.metric == "freshness_lag_seconds",
            Profile.column_name.is_(None),
            Profile.segment.is_(None),
        )
        .order_by(Profile.id.desc())
        .limit(1)
        .correlate(latest)
        .scalar_subquery()
    )
    linked_anomaly = (
        select(Anomaly.id)
        .where(Anomaly.dataset_id == Dataset.id, Anomaly.incident_id == Incident.id)
        .correlate(Dataset, Incident)
        .exists()
    )
    linked_check = (
        select(CheckResult.id)
        .where(CheckResult.dataset_id == Dataset.id, CheckResult.incident_id == Incident.id)
        .correlate(Dataset, Incident)
        .exists()
    )
    incident_level = (
        select(func.max(case((Incident.severity.in_(("high", "critical")), 2), else_=1)))
        .where(Incident.status != "resolved", or_(linked_anomaly, linked_check))
        .correlate(Dataset)
        .scalar_subquery()
    )
    health = case(
        (or_(latest.c.status == "failed", incident_level >= 2), "critical"),
        (or_(incident_level == 1, freshness > Dataset.freshness_sla_seconds), "warning"),
        (latest.c.last_run_id.is_(None), "unknown"),
        else_="healthy",
    )
    return (
        select(
            Dataset.id,
            Dataset.node_id,
            Dataset.layer,
            Dataset.name,
            Dataset.description,
            Dataset.owner,
            Dataset.tags,
            Dataset.freshness_sla_seconds,
            latest.c.last_run_id,
            latest.c.last_run_at,
            freshness.label("freshness_lag_seconds"),
            health.label("health"),
        )
        .select_from(Dataset)
        .outerjoin(latest, true())
    )


def _dataset_columns(session: Session, dataset_id: UUID) -> list[DatasetColumnRead]:
    catalog = {
        column.name: DatasetColumnRead.model_validate(column)
        for column in session.scalars(
            select(DatasetColumn)
            .where(DatasetColumn.dataset_id == dataset_id)
            .order_by(DatasetColumn.ordinal, DatasetColumn.name)
        )
    }
    snapshot = PipelineRun.details["schema_snapshot"]
    observed = cast(
        list[object] | None,
        session.scalar(
            select(snapshot)
            .where(
                PipelineRun.dataset_id == dataset_id,
                PipelineRun.status == "succeeded",
                PipelineRun.finished_at.is_not(None),
                func.jsonb_typeof(snapshot) == "array",
            )
            .order_by(PipelineRun.finished_at.desc(), PipelineRun.id.desc())
            .limit(1)
        ),
    )
    if observed is None:
        return list(catalog.values())

    columns: list[DatasetColumnRead] = []
    for entry in observed:
        column = DatasetColumnRead.model_validate(entry)
        annotations = catalog.get(column.name)
        if annotations is not None:
            column = column.model_copy(
                update={"is_pii": annotations.is_pii, "description": annotations.description}
            )
        columns.append(column)
    return sorted(columns, key=lambda column: (column.ordinal, column.name))


def _profile_statement() -> Select[*tuple[Any, ...]]:
    return select(
        Profile.id,
        Profile.pipeline_run_id,
        Profile.measured_at,
        PipelineRun.tick,
        Profile.column_name,
        Profile.segment,
        Profile.metric,
        Profile.value,
    ).join(PipelineRun, PipelineRun.id == Profile.pipeline_run_id)


def _latest_profile(session: Session, dataset_id: UUID) -> ProfileSnapshot | None:
    anchor = session.execute(
        select(Profile.pipeline_run_id, Profile.measured_at, PipelineRun.tick)
        .join(PipelineRun, PipelineRun.id == Profile.pipeline_run_id)
        .where(Profile.dataset_id == dataset_id, PipelineRun.status == "succeeded")
        .order_by(Profile.measured_at.desc(), Profile.id.desc())
        .limit(1)
    ).one_or_none()
    if anchor is None:
        return None
    metrics = session.execute(
        _profile_statement()
        .where(Profile.dataset_id == dataset_id, Profile.pipeline_run_id == anchor.pipeline_run_id)
        .order_by(Profile.id)
    )
    return ProfileSnapshot(
        pipeline_run_id=anchor.pipeline_run_id,
        measured_at=anchor.measured_at,
        tick=anchor.tick,
        metrics=[ProfileRead.model_validate(row) for row in metrics],
    )


@router.get("")
def list_datasets(
    session: DbSession, params: ReadPage, layer: DatasetLayer | None = None
) -> Page[DatasetRead]:
    statement = _dataset_statement()
    if layer is not None:
        statement = statement.where(Dataset.layer == layer)
    return paginate(session, statement, key=Dataset.id.label("id"), params=params).map(
        DatasetRead.model_validate
    )


@router.get("/{id}")
def get_dataset(id: str, session: DbSession) -> DatasetDetail:
    row = session.execute(_dataset_statement().where(dataset_match(id))).one_or_none()
    if row is None:
        raise NotFoundError("dataset not found", context={"dataset_id": id})
    dataset = DatasetRead.model_validate(row)
    return DatasetDetail(
        **dataset.model_dump(),
        columns=_dataset_columns(session, dataset.id),
        latest_profile=_latest_profile(session, dataset.id),
    )


@router.get("/{id}/profiles")
def get_dataset_profiles(
    id: str,
    session: DbSession,
    params: ReadPage,
    column: str | None = None,
    metric: str | None = None,
    segment: str | None = None,
    from_: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    to: AwareDatetime | None = None,
) -> Page[ProfileRead]:
    if from_ is not None and to is not None and from_ >= to:
        raise InvalidInputError("'from' must precede 'to'")
    dataset_id = session.scalar(select(Dataset.id).where(dataset_match(id)))
    if dataset_id is None:
        raise NotFoundError("dataset not found", context={"dataset_id": id})

    statement = _profile_statement().where(Profile.dataset_id == dataset_id)
    if column is not None:
        statement = statement.where(Profile.column_name == column)
    if metric is not None:
        statement = statement.where(Profile.metric == metric)
    if segment is not None:
        statement = statement.where(Profile.segment == segment)
    if from_ is not None:
        statement = statement.where(Profile.measured_at >= from_)
    if to is not None:
        statement = statement.where(Profile.measured_at < to)
    return paginate(
        session,
        statement,
        key=Profile.id.label("id"),
        timestamp=Profile.measured_at.label("measured_at"),
        params=params,
    ).map(ProfileRead.model_validate)
