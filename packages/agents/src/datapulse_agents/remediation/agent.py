"""RemediationAgent: produce a policy-governed `RemediationPlan` from an accepted hypothesis."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.remediation.policy import classify_risk, requires_approvers_for
from datapulse_agents.remediation.prompts import (
    PROMPT_VERSION,
    PROPOSE_PLAN_TOOL,
    InvalidPlanDraftError,
    PlanDraftInput,
    build_plan_retry_message,
    build_remediation_request,
    parse_plan_draft,
)
from datapulse_agents.runtime.budget import BudgetExceededError, BudgetLimits
from datapulse_agents.runtime.recorder import AgentRecorder
from datapulse_agents.tools import AgentTools
from datapulse_agents.tools.knowledge import SearchKnowledgeInput
from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import Incident, IncidentEvent, RemediationPlan
from datapulse_core.errors import (
    DataPulseError,
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
)
from datapulse_core.events import plan_proposed_event, stage_event
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import LLMMessage, LLMProvider, LLMRequest, LLMResponse
from datapulse_core.models import RemediationPlanProposal, RootCauseHypothesis, Severity

__all__ = ["RemediationAgent", "RemediationResult"]


@dataclass(frozen=True, slots=True)
class RemediationResult:
    """Persisted remediation plan produced for an incident."""

    plan_id: UUID
    plan_number: int
    incident_id: UUID
    run_id: UUID
    plan: RemediationPlanProposal


class RemediationAgent:
    """Propose a reversible, policy-governed `RemediationPlan` from an accepted hypothesis.

    When the model's draft is invalid (for example a SQL action whose statements do not
    parse as SQL in `sql_dialect`, or an unqualified target node), the agent tells it
    what was wrong and asks again, up to `max_retries` times, before failing the run.
    """

    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: LLMProvider,
        model: str,
        budget: BudgetLimits,
        *,
        tools: AgentTools | None = None,
        prompt_version: str = PROMPT_VERSION,
        sql_dialect: str = "duckdb",
        max_retries: int = 1,
        on_commit: Callable[[UUID, str], None] | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        self._sessions = sessions
        self._provider = provider
        self._model = model
        self._tools = tools
        self._prompt_version = prompt_version
        self._sql_dialect = sql_dialect
        self._max_retries = max_retries
        self._on_commit = on_commit
        self._recorder = AgentRecorder(sessions, budget, on_commit=on_commit)
        self._incidents = IncidentService()

    def propose(self, incident_id: UUID) -> RemediationResult:
        """Generate, validate, and persist a `RemediationPlan` for an incident with a hypothesis."""
        with session_scope(self._sessions) as session:
            incident = session.get(Incident, incident_id)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            if incident.hypothesis is None:
                raise InvalidInputError(
                    "remediation requires an accepted root cause hypothesis",
                    context={"incident_id": str(incident_id)},
                )
            hypothesis = RootCauseHypothesis.model_validate(incident.hypothesis)
            incident_title = incident.title
            incident_severity = cast(Severity, incident.severity)

        runbook_snippets: list[str] = []
        if self._tools is not None:
            with suppress(DataPulseError):
                kb = self._tools.search_knowledge(
                    SearchKnowledgeInput(
                        query=f"{hypothesis.category} {hypothesis.root_node} remediation",
                        limit=2,
                        doc_types=("runbook",),
                    )
                )
                runbook_snippets = [hit.content for hit in kb.hits]

        run_id = self._recorder.start("remediation", self._model, incident_id=incident_id)
        try:
            request = build_remediation_request(
                self._model,
                incident_title=incident_title,
                incident_severity=incident_severity,
                hypothesis=hypothesis,
                runbook_snippets=runbook_snippets or None,
                version=self._prompt_version,
                sql_dialect=self._sql_dialect,
            )
            draft = self._request_draft(
                run_id, request, summary=f"Proposing remediation plan for {hypothesis.root_node}."
            )

            # Policy deterministically controls risk and requires_approvers (never the LLM).
            risk = classify_risk(
                draft.action, draft.target_nodes, incident_severity=incident_severity
            )
            approvers = requires_approvers_for(risk)
            proposal = RemediationPlanProposal(
                action=draft.action,
                target_nodes=draft.target_nodes,
                statements=draft.statements,
                rollback=draft.rollback,
                risk=risk,
                requires_approvers=approvers,
                rationale=draft.rationale,
            )

            with session_scope(self._sessions) as session:
                plan_row = RemediationPlan(
                    incident_id=incident_id,
                    agent_run_id=run_id,
                    action=proposal.action,
                    target_nodes=list(proposal.target_nodes),
                    statements=list(proposal.statements),
                    rollback=list(proposal.rollback),
                    risk=proposal.risk,
                    requires_approvers=proposal.requires_approvers,
                    rationale=proposal.rationale,
                    status="proposed",
                )
                session.add(plan_row)
                session.flush()

                self._incidents.transition(
                    session,
                    incident_id,
                    "proposed",
                    actor_type="agent",
                    actor="remediation",
                    payload={"plan_id": str(plan_row.id), "action": proposal.action},
                )
                payload = proposal.model_dump(mode="json") | {
                    "plan_id": str(plan_row.id),
                    "plan_number": plan_row.number,
                }
                session.add(
                    IncidentEvent(
                        incident_id=incident_id,
                        actor_type="agent",
                        actor="remediation",
                        event_type="plan.proposed",
                        payload=payload,
                    )
                )
                stage_event(
                    session,
                    plan_proposed_event(
                        incident_id=incident_id,
                        plan_id=plan_row.id,
                        risk=proposal.risk,
                    ),
                )
                self._recorder.finish(run_id, "succeeded", result=payload, session=session)
                plan_id = plan_row.id
                plan_number = plan_row.number
        except BudgetExceededError:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, DataPulseError) else "remediation_failed"
            self._recorder.finish(run_id, "failed", error=code)
            raise

        if self._on_commit is not None:
            with suppress(Exception):
                self._on_commit(incident_id, "plan.proposed")

        return RemediationResult(
            plan_id=plan_id,
            plan_number=plan_number,
            incident_id=incident_id,
            run_id=run_id,
            plan=proposal,
        )

    def _request_draft(self, run_id: UUID, request: LLMRequest, *, summary: str) -> PlanDraftInput:
        """Ask for a plan, re-asking with the validation problems when the draft is invalid."""
        messages = list(request.messages)
        attempt = 0
        while True:
            response = self._recorder.complete(
                run_id,
                self._provider,
                request.model_copy(update={"messages": messages}),
                partial_summary=summary,
            )
            call = next((c for c in response.tool_calls if c.name == PROPOSE_PLAN_TOOL), None)
            if call is None:
                raise DependencyUnavailableError("the model did not call propose_remediation_plan")
            try:
                return parse_plan_draft(call, dialect=self._sql_dialect)
            except InvalidPlanDraftError as exc:
                if attempt >= self._max_retries:
                    raise
                attempt += 1
                messages.extend([_assistant_turn(response), build_plan_retry_message(call.id, exc)])


def _assistant_turn(response: LLMResponse) -> LLMMessage:
    if response.assistant_message is not None:
        return response.assistant_message
    blocks: list[dict[str, Any]] = []
    if response.content:
        blocks.append({"type": "text", "text": response.content})
    blocks.extend(
        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        for call in response.tool_calls
    )
    return LLMMessage(role="assistant", content=blocks)
