"""Persist agent activity and stop an investigation when its budget runs out."""

from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext, suppress
from datetime import UTC, datetime
from decimal import Decimal
from time import perf_counter_ns
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.runtime.budget import (
    BudgetExceededError,
    BudgetLimits,
    BudgetUsage,
    BudgetViolation,
    NonnegativeCost,
)
from datapulse_agents.tools import AgentTools, untrusted_tool_result
from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import AgentRun, AgentStep, Incident
from datapulse_core.errors import ConflictError, DataPulseError, NotFoundError
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import (
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ToolCall,
)
from datapulse_core.tracing import start_span

type AgentName = Literal["triage", "rca", "sql", "remediation", "rule_suggestion"]
type StepType = Literal["reason", "tool", "hypothesis", "error"]
type RunOutcome = Literal["succeeded", "failed", "escalated", "cancelled"]


class StepResult(BaseModel):
    """Output and usage filled in by the code that performs a step."""

    model_config = ConfigDict(validate_assignment=True)

    output: dict[str, JsonValue] = Field(default_factory=dict)
    usage: LLMUsage = LLMUsage(input_tokens=0, output_tokens=0)
    cost_usd: NonnegativeCost = Decimal(0)


class AgentRecorder:
    """Use application sessions to record runs separately from agent tool access."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        limits: BudgetLimits,
        *,
        on_commit: Callable[[UUID, str], None] | None = None,
    ) -> None:
        self._sessions = sessions
        self._limits = limits
        self._incidents = IncidentService()
        self._on_commit = on_commit

    def start(self, agent: AgentName, model: str, *, incident_id: UUID | None = None) -> UUID:
        with session_scope(self._sessions) as session:
            if incident_id is not None and session.get(Incident, incident_id) is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            run = AgentRun(
                agent=agent, model=model, incident_id=incident_id, started_at=datetime.now(UTC)
            )
            session.add(run)
            session.flush()
            return run.id

    def finish(
        self,
        run_id: UUID,
        outcome: RunOutcome,
        *,
        result: dict[str, JsonValue] | None = None,
        error: str | None = None,
        session: Session | None = None,
    ) -> None:
        """Finalize a run, optionally within the caller's transaction."""
        scope = session_scope(self._sessions) if session is None else nullcontext(session)
        with scope as db:
            run = _locked_run(db, run_id)
            if run.outcome != outcome:
                _require_active(run)
                run.outcome = outcome
                run.finished_at = datetime.now(UTC)
                run.result = result
                run.error = error

    def complete(
        self,
        run_id: UUID,
        provider: LLMProvider,
        request: LLMRequest,
        *,
        partial_summary: str | None = None,
    ) -> LLMResponse:
        with (
            start_span(
                "agent.step.reason",
                attributes={"agent_run_id": str(run_id), "model": request.model},
            ),
            self.step(
                run_id,
                "reason",
                request.model_dump(mode="json"),
                partial_summary=partial_summary,
            ) as recorded,
        ):
            response = provider.complete(request)
            recorded.usage = response.usage
            recorded.cost_usd = Decimal(str(response.cost_usd))
            recorded.output = response.model_dump(mode="json")
        return response

    def call_tool(
        self,
        run_id: UUID,
        tools: AgentTools,
        call: ToolCall,
        *,
        partial_summary: str | None = None,
    ) -> LLMMessage:
        with (
            start_span(
                f"agent.tool.{call.name}",
                attributes={"agent_run_id": str(run_id), "tool": call.name},
            ),
            self.step(
                run_id,
                "tool",
                call.model_dump(mode="json"),
                name=call.name,
                partial_summary=partial_summary,
            ) as recorded,
        ):
            result = tools.invoke(call)
            recorded.output = {"result": result.model_dump(mode="json")}
            message = untrusted_tool_result(call.id, result)
        return message

    @contextmanager
    def step(
        self,
        run_id: UUID,
        step_type: StepType,
        inputs: dict[str, JsonValue],
        *,
        name: str | None = None,
        partial_summary: str | None = None,
    ) -> Generator[StepResult]:
        """Measure an operation while serializing steps for this run in the database."""
        failure: Exception | None = None
        incident_id: UUID | None = None
        with session_scope(self._sessions) as session:
            run = _locked_run(session, run_id)
            incident_id = run.incident_id
            _require_active(run)
            violation = self._limits.check(_usage(run), before_step=True)
            if violation is None:
                recorded = StepResult()
                started = perf_counter_ns()
                try:
                    yield recorded
                except Exception as exc:
                    failure = exc
                    recorded.output = {
                        "code": exc.code if isinstance(exc, DataPulseError) else "operation_failed",
                    }
                latency_ms = (perf_counter_ns() - started) // 1_000_000
                run.step_count += 1
                run.input_tokens += recorded.usage.input_tokens
                run.output_tokens += recorded.usage.output_tokens
                run.cost_usd += recorded.cost_usd
                session.add(
                    AgentStep(
                        agent_run_id=run.id,
                        position=run.step_count,
                        step_type="error" if failure is not None else step_type,
                        name=name,
                        input=inputs,
                        output=recorded.output,
                        input_tokens=recorded.usage.input_tokens,
                        output_tokens=recorded.usage.output_tokens,
                        cost_usd=recorded.cost_usd,
                        latency_ms=latency_ms,
                    )
                )
                violation = self._limits.check(_usage(run))
            if violation is not None:
                self._exhaust(session, run, violation, partial_summary)

        # Both the evidence and any escalation must commit before stopping the caller.
        if incident_id is not None and self._on_commit is not None:
            event_name = "incident.status_changed" if violation is not None else "agent.step"
            with suppress(Exception):
                self._on_commit(incident_id, event_name)
        if violation is not None:
            raise BudgetExceededError(run_id, violation.details()) from failure
        if failure is not None:
            raise failure

    def _exhaust(
        self,
        session: Session,
        run: AgentRun,
        violation: BudgetViolation,
        partial_summary: str | None,
    ) -> None:
        summary = partial_summary or (
            f"Stopped after {run.step_count} recorded steps and "
            f"{run.input_tokens + run.output_tokens} tokens."
        )
        budget = violation.details()
        run.outcome = run.error = BudgetExceededError.code
        run.finished_at = datetime.now(UTC)
        run.result = {"summary": summary, "budget": budget}
        if run.incident_id is not None:
            incident = session.get(Incident, run.incident_id, with_for_update=True)
            if incident is not None and incident.status == "investigating":
                self._incidents.transition(
                    session,
                    incident.id,
                    "escalated",
                    actor_type="system",
                    actor="agent_runtime",
                    payload={
                        "reason": BudgetExceededError.code,
                        "agent_run_id": str(run.id),
                        "summary": summary,
                        "budget": budget,
                    },
                )


def _locked_run(session: Session, run_id: UUID) -> AgentRun:
    run = session.get(AgentRun, run_id, with_for_update=True)
    if run is None:
        raise NotFoundError("agent run not found", context={"agent_run_id": str(run_id)})
    return run


def _require_active(run: AgentRun) -> None:
    if run.outcome == BudgetExceededError.code:
        details: object = (run.result or {}).get("budget")
        raise BudgetExceededError(
            run.id, cast("dict[str, JsonValue]", details) if isinstance(details, dict) else {}
        )
    if run.outcome is not None:
        raise ConflictError("agent run is already finished", context={"agent_run_id": str(run.id)})


def _usage(run: AgentRun) -> BudgetUsage:
    return BudgetUsage(run.step_count, run.input_tokens + run.output_tokens, run.cost_usd)
