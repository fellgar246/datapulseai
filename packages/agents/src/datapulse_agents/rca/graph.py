"""LangGraph root cause analysis workflow: plan -> act -> hypothesize -> verify -> conclude."""

import json
import re
from collections.abc import Callable
from contextlib import suppress
from typing import Any, Literal, cast
from uuid import UUID

from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from pydantic import ValidationError
from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session, sessionmaker

from datapulse_agents.rca.feedback import load_reviewer_feedback
from datapulse_agents.rca.prompts import (
    ESCALATE_INCIDENT_TOOL,
    PROMPT_VERSION,
    SUBMIT_HYPOTHESIS_TOOL,
    build_plan_messages,
    build_rca_request,
    load_prompt,
    normalize_sql,
    parse_escalation_call,
    parse_hypothesis_call,
)
from datapulse_agents.rca.reconciliation import reconciliation_diagnostic
from datapulse_agents.rca.state import (
    RCAContext,
    RCAIncident,
    RCAReconciliation,
    RCAResult,
    RCASignal,
    RCAState,
)
from datapulse_agents.rca.verify import query_result_digest, result_digest, verify_hypothesis
from datapulse_agents.runtime.budget import BudgetExceededError, BudgetLimits
from datapulse_agents.runtime.recorder import AgentRecorder
from datapulse_agents.tools import AgentTools, untrusted_json
from datapulse_agents.tools.models import RunSqlInput, RunSqlOutput
from datapulse_core.db.session import session_scope
from datapulse_core.db.tables import (
    Anomaly,
    CheckResult,
    Dataset,
    Incident,
    IncidentEvent,
    PipelineRun,
    QualityRule,
)
from datapulse_core.errors import (
    DataPulseError,
    DependencyUnavailableError,
    InvalidTransitionError,
    NotFoundError,
)
from datapulse_core.ids import new_id
from datapulse_core.incidents.service import IncidentService
from datapulse_core.interfaces import LLMMessage, LLMProvider, LLMResponse, ToolCall
from datapulse_core.models import EvidenceKind

__all__ = ["RCAAgent", "build_rca_graph"]

_UNTRUSTED_OUTPUT_RE = re.compile(
    r"<untrusted_tool_output>\n(.*?)\n</untrusted_tool_output>", re.DOTALL
)
_EVIDENCE_TOOLS: dict[str, EvidenceKind] = {
    "get_lineage": "lineage",
    "get_profile_history": "profile",
    "get_anomalies": "profile",
    "get_check_results": "check",
    "get_recent_changes": "change",
    "search_knowledge": "knowledge",
}


def build_rca_graph(
    sessions: sessionmaker[Session],
    provider: LLMProvider,
    tools: AgentTools,
    recorder: AgentRecorder,
    model: str,
    *,
    min_confidence: float = 0.5,
    prompt_version: str = PROMPT_VERSION,
) -> Any:
    """Compile the explicit LangGraph StateGraph for root cause analysis."""
    incidents = IncidentService()

    def _assistant_turn(response: LLMResponse) -> LLMMessage:
        if response.assistant_message is not None:
            return response.assistant_message
        blocks: list[dict[str, Any]] = []
        if response.content:
            blocks.append({"type": "text", "text": response.content})
        for call in response.tool_calls:
            blocks.append(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
            )
        return LLMMessage(role="assistant", content=blocks if blocks else response.content)

    def _process_reasoning_response(state: RCAState, response: LLMResponse) -> dict[str, Any]:
        messages = [*state.get("messages", []), _assistant_turn(response)]
        query_digests = dict(state.get("query_digests", {}))
        calls = response.tool_calls

        terminal = next(
            (
                call
                for call in calls
                if call.name in (SUBMIT_HYPOTHESIS_TOOL, ESCALATE_INCIDENT_TOOL)
            ),
            None,
        )
        if terminal is not None:
            update: dict[str, Any] = {
                "messages": messages,
                "pending_tool_calls": [],
                "candidate_hypothesis": None,
                "escalation_reason": None,
            }
            try:
                if len(calls) != 1:
                    update["escalation_reason"] = "ambiguous_model_decision"
                elif terminal.name == SUBMIT_HYPOTHESIS_TOOL:
                    update["candidate_hypothesis"] = parse_hypothesis_call(terminal, query_digests)
                else:
                    update["escalation_reason"] = parse_escalation_call(terminal)
            except DependencyUnavailableError:
                update["escalation_reason"] = "invalid_model_decision"
            return update

        if calls:
            return {
                "messages": messages,
                "pending_tool_calls": list(calls),
                "candidate_hypothesis": None,
                "escalation_reason": None,
            }

        reason = response.content.strip() or "the model stopped without submitting a hypothesis"
        return {
            "messages": messages,
            "pending_tool_calls": [],
            "candidate_hypothesis": None,
            "escalation_reason": reason,
        }

    def plan_node(state: RCAState) -> dict[str, Any]:
        context = state["context"]
        messages = build_plan_messages(context, version=prompt_version)
        query_digests = dict(state.get("query_digests", {}))
        diagnostic = reconciliation_diagnostic(context.reconciliations)
        observed = False
        if diagnostic is not None:
            query = diagnostic.query
            call = ToolCall(id=str(new_id()), name="run_sql_readonly", arguments={"query": query})
            try:
                evidence = recorder.call_tool(state["run_id"], tools, call)
            except BudgetExceededError:
                raise
            except DataPulseError:
                pass  # Retain the failed tool step and continue with the regular investigation.
            else:
                result = _extract_sql_output(evidence)
                if result is not None and result.rows:
                    observed = True
                    query_digests[normalize_sql(query)] = query_result_digest(result)
                    messages.append(
                        LLMMessage(
                            role="user",
                            content=(
                                f"{diagnostic.guidance}\n"
                                "Use get_check_results for the rule's dataset and "
                                "first_failed_tick. Also check upstream lineage or recent changes "
                                "on that dataset. Use direction=up for upstream lineage. Only "
                                "cite calls with non-empty outputs. Copy the supplied SQL exactly "
                                "when citing this recorded query.\n"
                                f"<untrusted_tool_output>\n{untrusted_json(diagnostic.rule)}\n"
                                "</untrusted_tool_output>\n"
                                f"<untrusted_query>\n{untrusted_json(RunSqlInput(query=query))}\n"
                                "</untrusted_query>\n"
                                f"<untrusted_tool_output>\n{untrusted_json(result)}\n"
                                "</untrusted_tool_output>"
                            ),
                        )
                    )
        candidate_root = context.incident.candidate_root_node or "unknown"
        response = recorder.complete(
            state["run_id"],
            provider,
            build_rca_request(
                model, messages, tools.specs, version=prompt_version, allow_decision=not observed
            ),
            partial_summary=f"RCA planned investigation starting from {candidate_root}.",
        )
        update = _process_reasoning_response(
            {**state, "messages": messages, "query_digests": query_digests},
            response,
        )
        update["query_digests"] = query_digests
        update["reconciliation_observed"] = observed
        update["plan_summary"] = response.content.strip() or f"Investigating {candidate_root}"
        return update

    def act_node(state: RCAState) -> dict[str, Any]:
        messages = list(state.get("messages", []))
        query_digests = dict(state.get("query_digests", {}))
        observed_evidence = dict(state.get("observed_evidence", {}))
        run_id = state["run_id"]
        plan_summary = state.get("plan_summary", "RCA gathered tool evidence.")

        for call in state.get("pending_tool_calls", []):
            try:
                tool_message = recorder.call_tool(run_id, tools, call, partial_summary=plan_summary)
            except BudgetExceededError:
                raise
            except DataPulseError as exc:
                error_payload = json.dumps({"error": exc.code})
                tool_message = LLMMessage(
                    role="user",
                    content=[
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": (
                                f"<untrusted_tool_output>\n{error_payload}\n</untrusted_tool_output>"
                            ),
                        }
                    ],
                )
            else:
                if call.name == "run_sql_readonly":
                    sql_text = call.arguments.get("query")
                    output = _extract_sql_output(tool_message)
                    if isinstance(sql_text, str) and output is not None:
                        query_digests[normalize_sql(sql_text)] = query_result_digest(output)
                elif (kind := _EVIDENCE_TOOLS.get(call.name)) is not None:
                    payload = _extract_tool_output(tool_message)
                    if _has_observation(kind, payload):
                        observed_evidence[call.id] = kind, result_digest(payload)
            messages.append(_annotate_tool_call_id(tool_message, call.id))

        return {
            "messages": messages,
            "pending_tool_calls": [],
            "query_digests": query_digests,
            "observed_evidence": observed_evidence,
        }

    def hypothesize_node(state: RCAState) -> dict[str, Any]:
        deciding = bool(state.get("reconciliation_observed") and state.get("observed_evidence"))
        instruction = load_prompt("hypothesize", prompt_version)
        if deciding:
            instruction = (
                "Use the recorded reconciliation query and at least one independent observed "
                "tool result. Keep only verified non-empty evidence. Call exactly one decision "
                "tool. Cite the supplied diagnostic by copying its SQL exactly."
            )
        messages = [
            *state.get("messages", []),
            LLMMessage(role="user", content=instruction),
        ]
        read_tools = () if deciding else tools.specs
        response = recorder.complete(
            state["run_id"],
            provider,
            build_rca_request(model, messages, read_tools, version=prompt_version),
            partial_summary=state.get("plan_summary", "RCA evaluated tool evidence."),
        )
        ambiguous = len(response.tool_calls) > 1 and any(
            call.name in (SUBMIT_HYPOTHESIS_TOOL, ESCALATE_INCIDENT_TOOL)
            for call in response.tool_calls
        )
        text_only = not response.tool_calls and bool(response.content.strip())
        if state.get("decision_retry_used") or not (ambiguous or text_only):
            return _process_reasoning_response({**state, "messages": messages}, response)

        # Do not replay an ambiguous turn with outstanding tool calls.
        if text_only:
            messages.append(_assistant_turn(response))
        messages.append(
            LLMMessage(
                role="user",
                content=(
                    "Use exactly one submission or escalation tool now. "
                    "Text alone does not submit a decision."
                ),
            )
        )
        response = recorder.complete(
            state["run_id"],
            provider,
            build_rca_request(model, messages, read_tools, version=prompt_version),
            partial_summary=state.get("plan_summary", "RCA retried its structured decision."),
        )
        return {
            **_process_reasoning_response({**state, "messages": messages}, response),
            "decision_retry_used": True,
        }

    def verify_node(state: RCAState) -> dict[str, Any]:
        hypothesis = state.get("candidate_hypothesis")
        if hypothesis is None:
            return {
                "verification": None,
                "escalation_reason": state.get("escalation_reason") or "no_hypothesis",
            }
        with recorder.step(
            state["run_id"],
            "hypothesis",
            {"hypothesis": hypothesis.model_dump(mode="json")},
            name="verify_hypothesis",
            partial_summary=f"Verifying hypothesis for {hypothesis.root_node}.",
        ) as recorded:
            verification = verify_hypothesis(
                hypothesis,
                tools,
                min_confidence=min_confidence,
                observed=state.get("observed_evidence"),
            )
            recorded.output = verification.model_dump(mode="json")

        if verification.accepted:
            return {
                "candidate_hypothesis": verification.hypothesis,
                "verification": verification,
                "escalation_reason": None,
            }
        return {
            "candidate_hypothesis": verification.hypothesis,
            "verification": verification,
            "escalation_reason": verification.reason or "verification_failed",
        }

    def conclude_node(state: RCAState) -> dict[str, Any]:
        incident_id = state["incident_id"]
        run_id = state["run_id"]
        verification = state.get("verification")
        accepted = verification is not None and verification.accepted
        hypothesis = verification.hypothesis if verification is not None else None

        with session_scope(sessions) as session:
            incident = session.get(Incident, incident_id, with_for_update=True)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            if incident.status != "investigating":
                raise InvalidTransitionError(
                    "the incident is no longer investigating",
                    context={"incident_id": str(incident_id), "status": incident.status},
                )

            if accepted and hypothesis is not None:
                payload = hypothesis.model_dump(mode="json")
                incident.hypothesis = payload
                incident.candidate_root_node = hypothesis.root_node
                incident.root_cause_category = hypothesis.category
                session.add(
                    IncidentEvent(
                        incident_id=incident_id,
                        actor_type="agent",
                        actor="rca",
                        event_type="agent.hypothesis",
                        payload=payload,
                    )
                )
                recorder.finish(run_id, "succeeded", result=payload, session=session)
                result = RCAResult(
                    incident_id=incident_id,
                    run_id=run_id,
                    outcome="accepted",
                    hypothesis=hypothesis,
                    verification=verification,
                )
                return {"outcome": "accepted", "result": result}

            reason = state.get("escalation_reason") or "unverified_hypothesis"
            escalation_payload: dict[str, Any] = {
                "reason": reason,
                "agent_run_id": str(run_id),
            }
            if verification is not None:
                escalation_payload["verification"] = verification.model_dump(mode="json")
            incidents.transition(
                session,
                incident_id,
                "escalated",
                actor_type="system",
                actor="rca",
                payload=escalation_payload,
            )
            recorder.finish(
                run_id,
                "escalated",
                result=escalation_payload,
                error=reason,
                session=session,
            )
            result = RCAResult(
                incident_id=incident_id,
                run_id=run_id,
                outcome="escalated",
                hypothesis=hypothesis,
                verification=verification,
                escalation_reason=reason,
            )
            return {"outcome": "escalated", "result": result}

    def route_after_reasoning(state: RCAState) -> Literal["act", "verify", "conclude"]:
        if state.get("candidate_hypothesis") is not None:
            return "verify"
        if state.get("pending_tool_calls"):
            return "act"
        return "conclude"

    graph: StateGraph[RCAState] = StateGraph(RCAState)
    graph.add_node("plan", plan_node)  # pyright: ignore[reportUnknownMemberType]
    graph.add_node("act", act_node)  # pyright: ignore[reportUnknownMemberType]
    graph.add_node("hypothesize", hypothesize_node)  # pyright: ignore[reportUnknownMemberType]
    graph.add_node("verify", verify_node)  # pyright: ignore[reportUnknownMemberType]
    graph.add_node("conclude", conclude_node)  # pyright: ignore[reportUnknownMemberType]

    graph.add_edge(START, "plan")
    graph.add_conditional_edges(
        "plan",
        route_after_reasoning,
        {"act": "act", "verify": "verify", "conclude": "conclude"},
    )
    graph.add_edge("act", "hypothesize")
    graph.add_conditional_edges(
        "hypothesize",
        route_after_reasoning,
        {"act": "act", "verify": "verify", "conclude": "conclude"},
    )
    graph.add_edge("verify", "conclude")
    graph.add_edge("conclude", END)
    return graph.compile()  # pyright: ignore[reportUnknownMemberType]


class RCAAgent:
    """Investigate an incident from its candidate root using a LangGraph workflow."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        provider: LLMProvider,
        tools: AgentTools,
        model: str,
        limits: BudgetLimits,
        *,
        min_confidence: float = 0.5,
        prompt_version: str = PROMPT_VERSION,
        on_commit: Callable[[UUID, str], None] | None = None,
    ) -> None:
        self._sessions = sessions
        self._model = model
        self._on_commit = on_commit
        self._recorder = AgentRecorder(sessions, limits, on_commit=on_commit)
        self._graph = build_rca_graph(
            sessions,
            provider,
            tools,
            self._recorder,
            model,
            min_confidence=min_confidence,
            prompt_version=prompt_version,
        )

    def run(self, incident_id: UUID) -> RCAResult:
        context = self._prepare(incident_id)
        run_id = self._recorder.start("rca", self._model, incident_id=incident_id)
        initial_state: RCAState = {
            "incident_id": incident_id,
            "run_id": run_id,
            "context": context,
            "messages": [],
            "pending_tool_calls": [],
            "query_digests": {},
        }
        try:
            final_state = self._graph.invoke(initial_state)
        except BudgetExceededError:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, DataPulseError) else "rca_failed"
            self._recorder.finish(run_id, "failed", error=code)
            raise
        result = cast(RCAResult, final_state["result"])
        if self._on_commit is not None:
            event_name = (
                "agent.hypothesis" if result.outcome == "accepted" else "incident.status_changed"
            )
            with suppress(Exception):
                self._on_commit(incident_id, event_name)
        return result

    def _prepare(self, incident_id: UUID) -> RCAContext:
        with session_scope(self._sessions) as session:
            incident = session.get(Incident, incident_id)
            if incident is None:
                raise NotFoundError("incident not found", context={"incident_id": str(incident_id)})
            if incident.status != "investigating":
                raise InvalidTransitionError(
                    "the incident must be in investigating status before RCA",
                    context={"incident_id": str(incident_id), "status": incident.status},
                )
            return RCAContext(
                incident=RCAIncident.model_validate(incident),
                signals=_signals(session, incident_id),
                reconciliations=_failed_reconciliations(session, incident_id),
                reviewer_feedback=load_reviewer_feedback(session, incident_id),
            )


def _annotate_tool_call_id(message: LLMMessage, call_id: str) -> LLMMessage:
    """Prefix each tool_result block with its exact `tool_call_id` so the model can cite it."""
    if not isinstance(message.content, list):
        return message
    updated: list[dict[str, Any]] = []
    for block in message.content:
        raw = block.get("content")
        if block.get("type") == "tool_result" and isinstance(raw, str):
            updated.append({**block, "content": f"tool_call_id: {call_id}\n{raw}"})
        else:
            updated.append(block)
    return LLMMessage(role=message.role, content=updated)


def _extract_sql_output(message: LLMMessage) -> RunSqlOutput | None:
    try:
        return RunSqlOutput.model_validate(_extract_tool_output(message))
    except ValidationError:
        return None


def _extract_tool_output(message: LLMMessage) -> Any:
    if not isinstance(message.content, list) or not message.content:
        return None
    raw = message.content[0].get("content")
    if not isinstance(raw, str):
        return None
    match = _UNTRUSTED_OUTPUT_RE.search(raw)
    if match is None:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def _has_observation(kind: EvidenceKind, payload: Any) -> bool:
    if kind == "lineage":
        return isinstance(payload, dict) and bool(cast("dict[str, object]", payload).get("edges"))
    if kind == "change":
        return isinstance(payload, dict) and any(
            cast("dict[str, object]", payload).get(section)
            for section in ("commits", "schema_diffs", "deploys")
        )
    if kind == "knowledge":
        return isinstance(payload, dict) and bool(cast("dict[str, object]", payload).get("hits"))
    return isinstance(payload, list) and bool(cast("list[object]", payload))


def _signals(session: Session, incident_id: UUID) -> tuple[RCASignal, ...]:
    observed = union_all(
        select(
            literal("anomaly").label("source"),
            Dataset.node_id.label("dataset"),
            Anomaly.kind.label("signal"),
            Anomaly.severity,
            Anomaly.score.label("value"),
            Anomaly.id,
        )
        .select_from(Anomaly)
        .join(Dataset, Dataset.id == Anomaly.dataset_id)
        .where(Anomaly.incident_id == incident_id),
        select(
            literal("check"),
            Dataset.node_id,
            QualityRule.rule_key,
            CheckResult.severity,
            CheckResult.observed_value,
            CheckResult.id,
        )
        .select_from(CheckResult)
        .join(Dataset, Dataset.id == CheckResult.dataset_id)
        .join(QualityRule, QualityRule.id == CheckResult.rule_id)
        .where(CheckResult.incident_id == incident_id),
    ).subquery()
    return tuple(
        RCASignal.model_validate(row)
        for row in session.execute(
            select(observed).order_by(
                observed.c.dataset, observed.c.source, observed.c.signal, observed.c.id
            )
        )
    )


def _failed_reconciliations(session: Session, incident_id: UUID) -> tuple[RCAReconciliation, ...]:
    rows = session.execute(
        select(Dataset.node_id, QualityRule, func.min(PipelineRun.tick))
        .select_from(CheckResult)
        .join(Dataset, Dataset.id == CheckResult.dataset_id)
        .join(QualityRule, QualityRule.id == CheckResult.rule_id)
        .join(PipelineRun, PipelineRun.id == CheckResult.pipeline_run_id)
        .where(
            CheckResult.incident_id == incident_id,
            CheckResult.status == "failed",
            QualityRule.rule_type == "reconciliation",
        )
        .group_by(Dataset.node_id, QualityRule.id)
        .order_by(Dataset.node_id, QualityRule.rule_key, QualityRule.version)
    )
    results: list[RCAReconciliation] = []
    for dataset, rule, first_tick in rows:
        left, right = rule.definition.get("left"), rule.definition.get("right")
        if isinstance(left, str) and isinstance(right, str):
            results.append(
                RCAReconciliation(
                    dataset=dataset,
                    rule_key=rule.rule_key,
                    first_failed_tick=first_tick,
                    left_sql=left,
                    right_sql=right,
                )
            )
    return tuple(results)
