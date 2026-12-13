"""Remediation plan inspection, approval quorum, and rejection endpoints."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from datapulse_api.auth import AuthenticatedUser, require_role
from datapulse_api.deps import DbSession, TaskQueueDep
from datapulse_core.approvals import ApprovalService
from datapulse_core.db.tables import Approval, RemediationPlan
from datapulse_core.errors import NotFoundError
from datapulse_core.models import IncidentStatus
from datapulse_core.queue.arq import EXECUTE_PLAN_TASK

__all__ = [
    "ApprovalRead",
    "ApprovePlanRequest",
    "PlanDecisionResponse",
    "PlanDetail",
    "RejectPlanRequest",
    "router",
]

router = APIRouter(prefix="/plans", tags=["plans"])


class ApprovalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan_id: UUID
    user_id: UUID
    decision: str
    comment: str | None
    created_at: datetime


class PlanDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    number: int
    incident_id: UUID
    action: str
    target_nodes: list[str]
    statements: list[str]
    rollback: list[str]
    risk: str
    requires_approvers: int
    rationale: str
    dry_run: dict[str, Any] | None
    status: str
    executed_at: datetime | None
    created_at: datetime
    approvals: list[ApprovalRead]


class ApprovePlanRequest(BaseModel):
    comment: str | None = None


class RejectPlanRequest(BaseModel):
    comment: Annotated[str, Field(min_length=1)]


class PlanDecisionResponse(BaseModel):
    plan_id: UUID
    incident_id: UUID
    plan_status: str
    incident_status: IncidentStatus
    approvals_count: int
    requires_approvers: int
    ready_to_execute: bool
    execution_task_id: str | None = None


@router.get("/{id}", dependencies=[Depends(require_role("viewer"))])
def get_plan(id: UUID, session: DbSession) -> PlanDetail:
    """Inspect a remediation plan along with all recorded reviewer decisions."""
    plan = session.get(RemediationPlan, id)
    if plan is None:
        raise NotFoundError("remediation plan not found", context={"plan_id": str(id)})
    approvals = list(
        session.scalars(
            select(Approval).where(Approval.plan_id == id).order_by(Approval.created_at)
        )
    )
    return PlanDetail(
        id=plan.id,
        number=plan.number,
        incident_id=plan.incident_id,
        action=plan.action,
        target_nodes=list(plan.target_nodes),
        statements=list(plan.statements),
        rollback=list(plan.rollback),
        risk=plan.risk,
        requires_approvers=plan.requires_approvers,
        rationale=plan.rationale,
        dry_run=plan.dry_run,
        status=plan.status,
        executed_at=plan.executed_at,
        created_at=plan.created_at,
        approvals=[ApprovalRead.model_validate(a) for a in approvals],
    )


@router.post("/{id}/approve")
async def approve_plan(
    id: UUID,
    session: DbSession,
    queue: TaskQueueDep,
    user: Annotated[AuthenticatedUser, Depends(require_role("approver"))],
    body: ApprovePlanRequest | None = None,
) -> PlanDecisionResponse:
    """Record an approval vote; enqueue execution once quorum is satisfied."""
    outcome = ApprovalService().approve(
        session,
        plan_id=id,
        user_id=user.user_id,
        actor=user.email,
        comment=body.comment if body is not None else None,
    )
    task_id: str | None = None
    if outcome.ready_to_execute:
        task_id = await queue.enqueue(
            EXECUTE_PLAN_TASK,
            {"plan_id": str(outcome.plan_id), "incident_id": str(outcome.incident_id)},
        )
    return PlanDecisionResponse(
        plan_id=outcome.plan_id,
        incident_id=outcome.incident_id,
        plan_status=outcome.plan_status,
        incident_status=outcome.incident_status,
        approvals_count=outcome.approvals_count,
        requires_approvers=outcome.requires_approvers,
        ready_to_execute=outcome.ready_to_execute,
        execution_task_id=task_id,
    )


@router.post("/{id}/reject")
async def reject_plan(
    id: UUID,
    body: RejectPlanRequest,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_role("approver"))],
) -> PlanDecisionResponse:
    """Reject a proposed plan with a mandatory comment."""
    outcome = ApprovalService().reject(
        session,
        plan_id=id,
        user_id=user.user_id,
        actor=user.email,
        comment=body.comment,
    )
    return PlanDecisionResponse(
        plan_id=outcome.plan_id,
        incident_id=outcome.incident_id,
        plan_status=outcome.plan_status,
        incident_status=outcome.incident_status,
        approvals_count=outcome.approvals_count,
        requires_approvers=outcome.requires_approvers,
        ready_to_execute=False,
        execution_task_id=None,
    )
