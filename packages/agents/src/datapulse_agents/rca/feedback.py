"""Reopen rejected investigations with reviewer feedback injected into RCA context."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Approval, Incident, IncidentEvent, RemediationPlan, User
from datapulse_core.errors import InvalidTransitionError, NotFoundError
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import LLMMessage

__all__ = [
    "ReviewerFeedback",
    "build_reviewer_feedback_message",
    "load_reviewer_feedback",
    "reopen_with_feedback",
]


class ReviewerFeedback(BaseModel):
    """One rejection comment recorded by a human reviewer on a remediation plan."""

    model_config = ConfigDict(frozen=True)

    plan_id: UUID
    reviewer: str
    comment: str
    created_at: datetime


def load_reviewer_feedback(session: Session, incident_id: UUID) -> tuple[ReviewerFeedback, ...]:
    """Load all `request_changes` reviewer comments for plans belonging to `incident_id`."""
    rows = session.execute(
        select(Approval.plan_id, User.email, Approval.comment, Approval.created_at)
        .join(RemediationPlan, Approval.plan_id == RemediationPlan.id)
        .join(User, Approval.user_id == User.id)
        .where(
            RemediationPlan.incident_id == incident_id,
            Approval.decision == "request_changes",
            Approval.comment.is_not(None),
        )
        .order_by(Approval.created_at, Approval.id)
    ).all()
    return tuple(
        ReviewerFeedback(
            plan_id=plan_id,
            reviewer=str(email),
            comment=str(comment),
            created_at=created_at,
        )
        for plan_id, email, comment, created_at in rows
        if comment and str(comment).strip()
    )


def build_reviewer_feedback_message(
    feedback: Sequence[ReviewerFeedback],
) -> LLMMessage | None:
    """Format reviewer rejection comments as a dedicated reviewer message for the new RCA."""
    if not feedback:
        return None
    lines = [
        "A previous remediation plan for this incident was rejected by a human reviewer.",
        "Incorporate the following reviewer feedback into your new root cause investigation:",
        "",
    ]
    for idx, item in enumerate(feedback, start=1):
        lines.append(f"{idx}. Reviewer ({item.reviewer}, plan {item.plan_id}): {item.comment}")
    return LLMMessage(role="user", content="\n".join(lines))


def reopen_with_feedback(
    session: Session,
    *,
    incident_id: UUID,
    actor: str = "system",
) -> tuple[ReviewerFeedback, ...]:
    """Transition a rejected incident back to `investigating` and record feedback in timeline."""
    incident = session.get(Incident, incident_id, with_for_update=True)
    if incident is None:
        raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
    if incident.status not in ("rejected", "rolled_back"):
        raise InvalidTransitionError(
            f"cannot reopen incident in status {incident.status!r} with reviewer feedback",
            context={"incident_id": str(incident_id), "status": incident.status},
        )

    feedback = load_reviewer_feedback(session, incident_id)
    IncidentService().transition(
        session,
        incident_id,
        "investigating",
        actor_type="system",
        actor=actor,
        payload={
            "reason": "reviewer_feedback",
            "feedback_count": len(feedback),
            "latest_comment": feedback[-1].comment if feedback else None,
        },
    )
    session.add(
        IncidentEvent(
            incident_id=incident_id,
            actor_type="system",
            actor=actor,
            event_type="rca.reopened_with_feedback",
            payload={
                "feedback_count": len(feedback),
                "comments": [
                    {
                        "plan_id": str(item.plan_id),
                        "reviewer": item.reviewer,
                        "comment": item.comment,
                    }
                    for item in feedback
                ],
            },
        )
    )
    session.flush()
    return feedback
