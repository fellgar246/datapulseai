"""Endpoints for inspecting and accepting LLM-generated quality rule suggestions."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from datapulse_api.auth import AuthenticatedUser, require_role
from datapulse_api.deps import DbSession
from datapulse_api.pagination import Page, paginate
from datapulse_api.routers._read import ReadPage
from datapulse_core.db.tables import RuleSuggestion
from datapulse_quality.suggestions import RuleSuggestionService

__all__ = ["RuleSuggestionDecisionResponse", "RuleSuggestionRead", "router"]

router = APIRouter(prefix="/rules", tags=["rules"])


class RuleSuggestionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    dataset_id: UUID
    rule_type: str
    definition: dict[str, Any]
    rationale: str
    status: str
    decided_by: UUID | None
    decided_at: datetime | None
    quality_rule_id: UUID | None
    created_at: datetime


class RuleSuggestionDecisionResponse(BaseModel):
    suggestion_id: UUID
    status: str
    quality_rule_id: UUID | None = None
    rule_key: str | None = None


@router.get("/suggestions", dependencies=[Depends(require_role("viewer"))])
def list_rule_suggestions(
    session: DbSession,
    params: ReadPage,
    status: Literal["pending", "accepted", "dismissed"] | None = "pending",
    dataset_id: UUID | None = None,
) -> Page[RuleSuggestionRead]:
    """List quality rule suggestions (pending by default)."""
    key = RuleSuggestion.id.label("id")
    statement = select(key, RuleSuggestion)
    if status is not None:
        statement = statement.where(RuleSuggestion.status == status)
    if dataset_id is not None:
        statement = statement.where(RuleSuggestion.dataset_id == dataset_id)
    return paginate(session, statement, key=key, params=params, descending=True).map(
        lambda row: RuleSuggestionRead.model_validate(row.RuleSuggestion)
    )


@router.post("/suggestions/{id}/accept")
def accept_rule_suggestion(
    id: UUID,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_role("engineer"))],
) -> RuleSuggestionDecisionResponse:
    """Accept a pending rule suggestion, creating an active QualityRule and audit entry."""
    suggestion, rule = RuleSuggestionService().accept_suggestion(
        session, suggestion_id=id, user_id=user.user_id, actor=user.email
    )
    return RuleSuggestionDecisionResponse(
        suggestion_id=suggestion.id,
        status=suggestion.status,
        quality_rule_id=rule.id,
        rule_key=rule.rule_key,
    )


@router.post("/suggestions/{id}/dismiss")
def dismiss_rule_suggestion(
    id: UUID,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_role("engineer"))],
) -> RuleSuggestionDecisionResponse:
    """Dismiss a pending rule suggestion without creating a QualityRule."""
    suggestion = RuleSuggestionService().dismiss_suggestion(
        session, suggestion_id=id, user_id=user.user_id, actor=user.email
    )
    return RuleSuggestionDecisionResponse(
        suggestion_id=suggestion.id,
        status=suggestion.status,
        quality_rule_id=None,
        rule_key=None,
    )
