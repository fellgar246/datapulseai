"""Human-in-the-loop approval quorum and rejection rules for remediation plans."""

from dataclasses import dataclass
from typing import cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from datapulse_core.audit import record_audit
from datapulse_core.db.tables import Approval, Incident, IncidentEvent, RemediationPlan
from datapulse_core.errors import ConflictError, InvalidInputError, NotFoundError
from datapulse_core.events import plan_decision_event, stage_event
from datapulse_core.incidents.service import IncidentService
from datapulse_core.models import IncidentStatus

__all__ = ["ApprovalOutcome", "ApprovalService"]


@dataclass(frozen=True, slots=True)
class ApprovalOutcome:
    """Result of recording an approval or rejection decision on a remediation plan."""

    plan_id: UUID
    incident_id: UUID
    plan_status: str
    incident_status: IncidentStatus
    approvals_count: int
    requires_approvers: int
    ready_to_execute: bool


class ApprovalService:
    """Enforce distinct-approver quorum, mandatory rejection comments, and state transitions."""

    def __init__(self) -> None:
        self._incidents = IncidentService()

    def approve(
        self,
        session: Session,
        *,
        plan_id: UUID,
        user_id: UUID,
        actor: str,
        comment: str | None = None,
    ) -> ApprovalOutcome:
        """Record an approval vote; transition to `approved` once quorum is reached."""
        plan = self._lock_plan(session, plan_id)
        if plan.status != "proposed":
            raise ConflictError(
                f"cannot approve plan in status {plan.status!r}",
                context={"plan_id": str(plan_id), "status": plan.status},
            )
        self._ensure_user_has_not_voted(session, plan_id, user_id)

        cleaned_comment = comment.strip() if comment and comment.strip() else None
        session.add(
            Approval(
                plan_id=plan_id,
                user_id=user_id,
                decision="approve",
                comment=cleaned_comment,
            )
        )
        session.flush()

        approved_count = self._count_approvals(session, plan_id)
        session.add(
            IncidentEvent(
                incident_id=plan.incident_id,
                actor_type="human",
                actor=actor,
                event_type="plan.approval_recorded",
                payload={
                    "plan_id": str(plan_id),
                    "approvals": approved_count,
                    "required": plan.requires_approvers,
                    "comment": cleaned_comment,
                },
            )
        )

        ready_to_execute = approved_count >= plan.requires_approvers
        record_audit(
            session,
            actor=actor,
            actor_user_id=user_id,
            action="plan.approved" if ready_to_execute else "plan.approval_recorded",
            resource_type="remediation_plan",
            resource_id=plan_id,
            details={
                "incident_id": str(plan.incident_id),
                "approvals": approved_count,
                "required": plan.requires_approvers,
                "comment": cleaned_comment,
            },
        )
        if ready_to_execute:
            plan.status = "approved"
            self._incidents.transition(
                session,
                plan.incident_id,
                "approved",
                actor_type="human",
                actor=actor,
                payload={"plan_id": str(plan_id), "approvals": approved_count},
            )
            stage_event(
                session,
                plan_decision_event(
                    plan_id=plan_id,
                    approved=True,
                    actor=actor,
                    comment=cleaned_comment,
                ),
            )
            incident_status: IncidentStatus = "approved"
        else:
            incident = session.get(Incident, plan.incident_id)
            incident_status = cast(IncidentStatus, incident.status if incident else "proposed")

        session.flush()
        return ApprovalOutcome(
            plan_id=plan_id,
            incident_id=plan.incident_id,
            plan_status=plan.status,
            incident_status=incident_status,
            approvals_count=approved_count,
            requires_approvers=plan.requires_approvers,
            ready_to_execute=ready_to_execute,
        )

    def reject(
        self,
        session: Session,
        *,
        plan_id: UUID,
        user_id: UUID,
        actor: str,
        comment: str,
    ) -> ApprovalOutcome:
        """Reject a proposed plan with a mandatory comment and transition incident to `rejected`."""
        cleaned_comment = comment.strip()
        if not cleaned_comment:
            raise InvalidInputError(
                "rejecting a remediation plan requires a non-empty comment",
                context={"plan_id": str(plan_id)},
            )

        plan = self._lock_plan(session, plan_id)
        if plan.status != "proposed":
            raise ConflictError(
                f"cannot reject plan in status {plan.status!r}",
                context={"plan_id": str(plan_id), "status": plan.status},
            )
        self._ensure_user_has_not_voted(session, plan_id, user_id)

        session.add(
            Approval(
                plan_id=plan_id,
                user_id=user_id,
                decision="request_changes",
                comment=cleaned_comment,
            )
        )
        plan.status = "rejected"
        self._incidents.transition(
            session,
            plan.incident_id,
            "rejected",
            actor_type="human",
            actor=actor,
            payload={"plan_id": str(plan_id), "comment": cleaned_comment},
        )
        stage_event(
            session,
            plan_decision_event(
                plan_id=plan_id,
                approved=False,
                actor=actor,
                comment=cleaned_comment,
            ),
        )
        record_audit(
            session,
            actor=actor,
            actor_user_id=user_id,
            action="plan.rejected",
            resource_type="remediation_plan",
            resource_id=plan_id,
            details={
                "incident_id": str(plan.incident_id),
                "comment": cleaned_comment,
            },
        )
        session.flush()

        approved_count = self._count_approvals(session, plan_id)
        return ApprovalOutcome(
            plan_id=plan_id,
            incident_id=plan.incident_id,
            plan_status=plan.status,
            incident_status="rejected",
            approvals_count=approved_count,
            requires_approvers=plan.requires_approvers,
            ready_to_execute=False,
        )

    def has_sufficient_approvals(self, session: Session, plan_id: UUID) -> bool:
        """Return True iff `plan_id` is `approved` with >= `requires_approvers` distinct votes."""
        plan = session.get(RemediationPlan, plan_id)
        if plan is None or plan.status != "approved":
            return False
        return self._count_approvals(session, plan_id) >= plan.requires_approvers

    @staticmethod
    def _lock_plan(session: Session, plan_id: UUID) -> RemediationPlan:
        plan = session.get(RemediationPlan, plan_id, with_for_update=True)
        if plan is None:
            raise NotFoundError("remediation plan not found", context={"plan_id": str(plan_id)})
        return plan

    @staticmethod
    def _ensure_user_has_not_voted(session: Session, plan_id: UUID, user_id: UUID) -> None:
        existing = session.scalar(
            select(Approval.id).where(Approval.plan_id == plan_id, Approval.user_id == user_id)
        )
        if existing is not None:
            raise ConflictError(
                "user has already recorded a decision for this remediation plan",
                context={"plan_id": str(plan_id), "user_id": str(user_id)},
            )

    @staticmethod
    def _count_approvals(session: Session, plan_id: UUID) -> int:
        count = session.scalar(
            select(func.count(func.distinct(Approval.user_id))).where(
                Approval.plan_id == plan_id,
                Approval.decision == "approve",
            )
        )
        return int(count or 0)
