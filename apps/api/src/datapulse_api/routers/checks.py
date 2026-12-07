"""Read quality check results."""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime
from sqlalchemy import Select, select

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, paginate
from datapulse_api.read_models import CheckRead, CheckStatus
from datapulse_api.routers._read import ReadPage, dataset_match
from datapulse_core.db.tables import CheckResult, Dataset, QualityRule

router = APIRouter(
    prefix="/checks", tags=["checks"], dependencies=[Depends(require_role("viewer"))]
)


def check_statement() -> Select[*tuple[Any, ...]]:
    return (
        select(
            CheckResult.id,
            Dataset.node_id.label("dataset"),
            CheckResult.dataset_id,
            CheckResult.pipeline_run_id,
            CheckResult.rule_id,
            QualityRule.rule_key,
            QualityRule.rule_type,
            CheckResult.incident_id,
            CheckResult.status,
            CheckResult.severity,
            CheckResult.observed_value,
            CheckResult.threshold,
            CheckResult.message,
            CheckResult.created_at,
        )
        .join(Dataset, Dataset.id == CheckResult.dataset_id)
        .join(QualityRule, QualityRule.id == CheckResult.rule_id)
    )


@router.get("")
def list_checks(
    session: DbSession,
    params: ReadPage,
    dataset: str | None = None,
    status: CheckStatus | None = None,
    since: AwareDatetime | None = None,
) -> Page[CheckRead]:
    statement = check_statement()
    if dataset is not None:
        statement = statement.where(dataset_match(dataset))
    if status is not None:
        statement = statement.where(CheckResult.status == status)
    if since is not None:
        statement = statement.where(CheckResult.created_at >= since)
    return paginate(
        session, statement, key=CheckResult.id.label("id"), params=params, descending=True
    ).map(CheckRead.model_validate)
