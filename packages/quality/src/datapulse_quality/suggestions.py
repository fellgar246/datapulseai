"""LLM-assisted quality rule suggestions from dataset profiles with manual human acceptance."""

import json
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.audit import record_audit
from datapulse_core.db.tables import Dataset, Profile, QualityRule, RuleSuggestion
from datapulse_core.errors import ConflictError, DependencyUnavailableError, NotFoundError
from datapulse_core.interfaces import LLMMessage, LLMProvider, LLMRequest, ToolSpec
from datapulse_quality.registry import stage_rule_version
from datapulse_quality.schema import Rule

__all__ = ["PROPOSE_RULES_TOOL", "RuleSuggestionService", "SuggestedRuleItem"]

PROPOSE_RULES_TOOL = "propose_quality_rules"
_RULE_ADAPTER: TypeAdapter[Rule] = TypeAdapter(Rule)

_SYSTEM_PROMPT = (
    "You are a data quality engineer. Inspect the dataset's observed profile metrics and "
    "propose concrete, well-scoped data quality rules by calling `propose_quality_rules`. "
    "Avoid duplicating existing rules. Each rule must conform to the DataPulse rule schema "
    "and include a concise rationale."
)


class SuggestedRuleItem(BaseModel):
    """One LLM-proposed quality rule with its rationale."""

    model_config = ConfigDict(frozen=True)

    rule: Rule
    rationale: Annotated[str, Field(min_length=1)]


class _ProposeRulesPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    suggestions: Annotated[list[SuggestedRuleItem], Field(min_length=1)]


class RuleSuggestionService:
    """Generate pending rule suggestions from profiles and apply human accept/dismiss decisions."""

    def suggest_from_profiles(
        self,
        session: Session,
        provider: LLMProvider,
        *,
        dataset_node_id: str,
        model: str,
        profile_limit: int = 50,
    ) -> list[RuleSuggestion]:
        """Ask the LLM to propose rules from recent profiles and store them as `pending`."""
        dataset = session.scalar(select(Dataset).where(Dataset.node_id == dataset_node_id))
        if dataset is None:
            raise NotFoundError("dataset not found", context={"dataset": dataset_node_id})

        profiles = list(
            session.scalars(
                select(Profile)
                .where(Profile.dataset_id == dataset.id)
                .order_by(Profile.measured_at.desc())
                .limit(profile_limit)
            )
        )
        existing_keys = list(
            session.scalars(
                select(QualityRule.rule_key).where(QualityRule.dataset_id == dataset.id).distinct()
            )
        )

        profile_summary: list[dict[str, Any]] = [
            {
                "column": p.column_name,
                "segment": p.segment,
                "metric": p.metric,
                "value": p.value,
                "measured_at": p.measured_at.isoformat(),
            }
            for p in profiles
        ]
        user_content = (
            f"Dataset: {dataset.node_id}\n"
            f"Existing rule keys: {json.dumps(existing_keys)}\n"
            f"Recent profiles:\n<untrusted_profiles>\n{json.dumps(profile_summary, indent=2)}\n"
            "</untrusted_profiles>\n\n"
            f"Call `{PROPOSE_RULES_TOOL}` with 1 or more suggested rules."
        )
        request = LLMRequest(
            model=model,
            system=_SYSTEM_PROMPT,
            messages=[LLMMessage(role="user", content=user_content)],
            tools=[
                ToolSpec(
                    name=PROPOSE_RULES_TOOL,
                    description="Propose validated quality rules derived from dataset profiles.",
                    input_schema=_ProposeRulesPayload.model_json_schema(),
                )
            ],
            max_tokens=1536,
        )
        response = provider.complete(request)
        call = next((c for c in response.tool_calls if c.name == PROPOSE_RULES_TOOL), None)
        if call is None:
            raise DependencyUnavailableError(f"the model did not call {PROPOSE_RULES_TOOL}")
        try:
            payload = _ProposeRulesPayload.model_validate(call.arguments)
        except ValidationError as exc:
            raise DependencyUnavailableError(
                "the model proposed an invalid quality rule suggestion",
                context={"errors": str(exc)},
            ) from None

        created: list[RuleSuggestion] = []
        for item in payload.suggestions:
            suggestion = RuleSuggestion(
                dataset_id=dataset.id,
                rule_type=item.rule.type,
                definition=item.rule.model_dump(mode="json"),
                rationale=item.rationale.strip(),
                status="pending",
            )
            session.add(suggestion)
            created.append(suggestion)
        session.flush()
        return created

    def accept_suggestion(
        self,
        session: Session,
        *,
        suggestion_id: UUID,
        user_id: UUID,
        actor: str,
    ) -> tuple[RuleSuggestion, QualityRule]:
        """Accept a pending suggestion, create the `QualityRule`, and record an audit entry."""
        suggestion = self._lock_pending(session, suggestion_id)
        rule = _RULE_ADAPTER.validate_python(suggestion.definition)

        latest = session.scalar(
            select(QualityRule)
            .where(QualityRule.rule_key == rule.id)
            .order_by(QualityRule.version.desc())
            .limit(1)
        )
        created_rule = stage_rule_version(
            session, suggestion.dataset_id, rule, latest, origin="suggested"
        )
        session.flush()

        suggestion.status = "accepted"
        suggestion.decided_by = user_id
        suggestion.decided_at = datetime.now(UTC)
        suggestion.quality_rule_id = created_rule.id

        record_audit(
            session,
            actor=actor,
            actor_user_id=user_id,
            action="rule_suggestion.accepted",
            resource_type="quality_rule",
            resource_id=created_rule.id,
            details={
                "suggestion_id": str(suggestion.id),
                "rule_key": created_rule.rule_key,
                "rule_type": created_rule.rule_type,
                "dataset_id": str(suggestion.dataset_id),
            },
        )
        session.flush()
        return suggestion, created_rule

    def dismiss_suggestion(
        self,
        session: Session,
        *,
        suggestion_id: UUID,
        user_id: UUID,
        actor: str,
    ) -> RuleSuggestion:
        """Dismiss a pending suggestion without creating a rule and record an audit entry."""
        suggestion = self._lock_pending(session, suggestion_id)
        suggestion.status = "dismissed"
        suggestion.decided_by = user_id
        suggestion.decided_at = datetime.now(UTC)

        record_audit(
            session,
            actor=actor,
            actor_user_id=user_id,
            action="rule_suggestion.dismissed",
            resource_type="rule_suggestion",
            resource_id=suggestion.id,
            details={
                "dataset_id": str(suggestion.dataset_id),
                "rule_type": suggestion.rule_type,
            },
        )
        session.flush()
        return suggestion

    @staticmethod
    def _lock_pending(session: Session, suggestion_id: UUID) -> RuleSuggestion:
        suggestion = session.get(RuleSuggestion, suggestion_id, with_for_update=True)
        if suggestion is None:
            raise NotFoundError(
                "rule suggestion not found", context={"suggestion_id": str(suggestion_id)}
            )
        if suggestion.status != "pending":
            raise ConflictError(
                f"rule suggestion is already {suggestion.status!r}",
                context={"suggestion_id": str(suggestion_id), "status": suggestion.status},
            )
        return suggestion
