"""Unit tests for the LangGraph RCA workflow and versioned prompts."""

from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from datapulse_agents.rca import (
    PROMPT_VERSION,
    RCAContext,
    RCAIncident,
    RCASignal,
    RCAState,
    build_rca_graph,
    load_prompt,
    query_result_digest,
)
from datapulse_agents.rca.prompts import (
    ESCALATE_INCIDENT_TOOL,
    SUBMIT_HYPOTHESIS_TOOL,
    build_plan_messages,
    normalize_sql,
    parse_hypothesis_call,
)
from datapulse_agents.rca.reconciliation import reconciliation_diagnostic
from datapulse_agents.rca.state import RCAReconciliation
from datapulse_agents.tools import untrusted_tool_result
from datapulse_agents.tools.changes import GetRecentChangesOutput
from datapulse_agents.tools.models import (
    GetLineageOutput,
    LineageEdgeOutput,
    LineageNodeOutput,
    RunSqlInput,
    RunSqlOutput,
)
from datapulse_core.db.tables import Incident, IncidentEvent
from datapulse_core.errors import ConfigurationError, InvalidInputError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import (
    LLMMessage,
    LLMRequest,
    LLMResponse,
    LLMUsage,
    ToolCall,
    ToolSpec,
)

pytestmark = pytest.mark.unit


class ScriptedProvider:
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return self._responses.pop(0)


class StubTools:
    def __init__(self, sql_outputs: dict[str, RunSqlOutput]) -> None:
        self._sql_outputs = sql_outputs
        self.sql_calls: list[str] = []
        self.specs = (
            ToolSpec(name="get_lineage", description="lineage", input_schema={"type": "object"}),
            ToolSpec(name="run_sql_readonly", description="sql", input_schema={"type": "object"}),
        )

    def invoke(self, call: ToolCall) -> Any:
        if call.name == "get_lineage":
            return GetLineageOutput(
                version=1,
                nodes=(
                    LineageNodeOutput(
                        node_id="source.orders", kind="source", layer="source", parent_node_id=None
                    ),
                    LineageNodeOutput(
                        node_id="raw.orders", kind="table", layer="raw", parent_node_id=None
                    ),
                ),
                edges=(
                    LineageEdgeOutput(
                        upstream="source.orders", downstream="raw.orders", origin="openlineage"
                    ),
                ),
            )
        if call.name == "get_recent_changes":
            return GetRecentChangesOutput(
                dataset=str(call.arguments.get("node_id", "raw.orders")),
                commits=(),
                schema_diffs=(),
                deploys=(),
            )
        if call.name == "run_sql_readonly":
            return self.run_sql_readonly(RunSqlInput(query=call.arguments["query"]))
        raise InvalidInputError("unexpected tool")

    def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput:
        self.sql_calls.append(request.query)
        if request.query not in self._sql_outputs:
            raise InvalidInputError("query blocked")
        return self._sql_outputs[request.query]


class FakeRecorder:
    def __init__(self) -> None:
        self.steps: list[tuple[str, str | None]] = []
        self.finished: list[tuple[UUID, str, dict[str, Any] | None, str | None]] = []

    def complete(
        self,
        run_id: UUID,
        provider: Any,
        request: LLMRequest,
        *,
        partial_summary: str | None = None,
    ) -> LLMResponse:
        self.steps.append(("reason", None))
        return provider.complete(request)

    def call_tool(
        self,
        run_id: UUID,
        tools: Any,
        call: ToolCall,
        *,
        partial_summary: str | None = None,
    ) -> LLMMessage:
        self.steps.append(("tool", call.name))
        result = tools.invoke(call)
        return untrusted_tool_result(call.id, result)

    @contextmanager
    def step(
        self,
        run_id: UUID,
        step_type: str,
        inputs: dict[str, Any],
        *,
        name: str | None = None,
        partial_summary: str | None = None,
    ) -> Any:
        self.steps.append((step_type, name))
        recorded = MagicMock()
        yield recorded

    def finish(
        self,
        run_id: UUID,
        outcome: str,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
        session: Any = None,
    ) -> None:
        self.finished.append((run_id, outcome, result, error))


class FakeSession:
    def __init__(self, incident: Incident) -> None:
        self.incident = incident
        self.added: list[Any] = []
        self.committed = False

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def get(self, model: type[Any], key: UUID, **kwargs: Any) -> Any:
        if model is Incident and key == self.incident.id:
            return self.incident
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def execute(self, stmt: Any) -> Any:
        return MagicMock()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _context(incident_id: UUID, candidate_root: str = "raw.orders") -> RCAContext:
    return RCAContext(
        incident=RCAIncident(
            id=incident_id,
            title="Schema drift on raw.orders",
            status="investigating",
            severity="high",
            candidate_root_node=candidate_root,
            detected_at=datetime.now(UTC),
        ),
        signals=(
            RCASignal(
                source="anomaly",
                dataset="raw.orders",
                signal="schema_change",
                severity="high",
                value=1.0,
            ),
        ),
    )


def _incident(incident_id: UUID) -> Incident:
    return Incident(
        id=incident_id,
        title="Schema drift on raw.orders",
        status="investigating",
        severity="high",
        candidate_root_node="raw.orders",
        detected_at=datetime.now(UTC),
    )


def _response(*tool_calls: ToolCall, content: str = "") -> LLMResponse:
    return LLMResponse(
        model="test-reasoning",
        content=content,
        tool_calls=list(tool_calls),
        usage=LLMUsage(input_tokens=100, output_tokens=40),
        cost_usd=0.001,
    )


def test_prompts_are_versioned_in_files() -> None:
    for name in ("system", "plan", "hypothesize"):
        text = load_prompt(name, PROMPT_VERSION)
        assert len(text) > 20
    with pytest.raises(ConfigurationError):
        load_prompt("system", "v999")


def test_plan_message_starts_from_candidate_root_and_escapes_delimiters() -> None:
    incident_id = new_id()
    ctx = _context(incident_id, candidate_root="raw.orders")
    messages = build_plan_messages(ctx)
    assert len(messages) == 1
    assert isinstance(messages[0].content, str)
    assert "raw.orders" in messages[0].content
    assert "<incident_data>" in messages[0].content


def test_parse_hypothesis_call_attaches_observed_digest_when_omitted() -> None:
    sql = "SELECT count(*) FROM raw.orders WHERE amount IS NULL"
    call = ToolCall(
        id="tc_1",
        name=SUBMIT_HYPOTHESIS_TOOL,
        arguments={
            "root_node": "source.orders",
            "category": "schema_change",
            "explanation": "Column amount was renamed to amount_cents.",
            "evidence": [
                {"kind": "query", "summary": "All amounts NULL", "query": f"  {sql}; "},
                {"kind": "lineage", "summary": "source.orders feeds raw.orders"},
            ],
            "confidence": 0.92,
        },
    )
    parsed = parse_hypothesis_call(call, {normalize_sql(sql): "abc123"})
    assert parsed.evidence[0].result_digest == "abc123"


@pytest.mark.parametrize("text_before_submission", [False, True])
def test_rca_graph_plan_act_hypothesize_verify_conclude_accepts_hypothesis(
    text_before_submission: bool,
) -> None:
    incident_id = new_id()
    run_id = new_id()
    sql = "SELECT count(*) AS null_amounts FROM raw.orders WHERE amount IS NULL"
    sql_out = RunSqlOutput(
        columns=("null_amounts",), rows=((85,),), truncated=False, elapsed_ms=2.0
    )
    tools = StubTools({sql: sql_out})
    recorder = FakeRecorder()
    incident = _incident(incident_id)
    fake_session = FakeSession(incident)

    text_response = (
        [_response(content='{"root_node":"raw.orders"}')] if text_before_submission else []
    )
    provider = ScriptedProvider(
        [
            _response(
                ToolCall(
                    id="tc_lin",
                    name="get_lineage",
                    arguments={"node_id": "raw.orders", "direction": "up", "depth": 2},
                ),
                ToolCall(id="tc_sql", name="run_sql_readonly", arguments={"query": sql}),
                content="Checking upstream lineage and null amounts in raw.orders.",
            ),
            *text_response,
            _response(
                ToolCall(
                    id="tc_hyp",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "source.orders",
                        "category": "schema_change",
                        "explanation": "Upstream renamed amount to amount_cents.",
                        "evidence": [
                            {"kind": "query", "summary": "85 NULL amounts", "query": sql},
                            {
                                "kind": "lineage",
                                "summary": "source.orders -> raw.orders",
                                "tool_call_id": "tc_lin",
                            },
                        ],
                        "confidence": 0.9,
                        "alternatives": ["raw.orders"],
                    },
                )
            ),
        ]
    )

    graph = build_rca_graph(
        lambda: fake_session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
        min_confidence=0.5,
    )
    initial: RCAState = {
        "incident_id": incident_id,
        "run_id": run_id,
        "context": _context(incident_id),
        "messages": [],
        "pending_tool_calls": [],
        "query_digests": {},
    }

    final = graph.invoke(initial)

    result = final["result"]
    assert result.outcome == "accepted"
    assert result.hypothesis is not None
    assert result.hypothesis.root_node == "source.orders"
    assert result.hypothesis.category == "schema_change"
    assert result.hypothesis.evidence[0].valid is True
    assert result.hypothesis.evidence[0].result_digest == query_result_digest(sql_out)
    # SQL was executed once during `act` and re-executed once during `verify`.
    assert tools.sql_calls == [sql, sql]
    assert incident.candidate_root_node == "source.orders"
    assert incident.root_cause_category == "schema_change"
    assert incident.hypothesis is not None
    assert any(
        isinstance(item, IncidentEvent) and item.event_type == "agent.hypothesis"
        for item in fake_session.added
    )
    assert recorder.finished[-1][1] == "succeeded"
    if text_before_submission:
        assert len(provider.requests) == 3
        assert provider.requests[-1].messages[-2].content == [
            {"type": "text", "text": '{"root_node":"raw.orders"}'}
        ]
        assert "Text alone does not submit a decision" in provider.requests[-1].messages[-1].content


def test_rca_graph_records_reconciliation_as_reproducible_evidence() -> None:
    incident_id = new_id()
    check = RCAReconciliation(
        dataset="marts.daily_revenue",
        rule_key="daily_revenue_order_count_reconciles",
        first_failed_tick=9,
        left_sql="SELECT count(*) FROM staging.orders;",
        right_sql="SELECT sum(order_count) FROM marts.order_totals",
    )
    diagnostic = reconciliation_diagnostic((check,))
    assert diagnostic is not None
    query = diagnostic.query
    assert query.count(";") == 0
    result = RunSqlOutput(
        columns=("expected_order_count", "model_order_count"),
        rows=((5, 100),),
        truncated=False,
        elapsed_ms=1.0,
    )
    tools = StubTools({query: result})
    provider = ScriptedProvider(
        [
            _response(ToolCall(id="lineage", name="get_lineage", arguments={})),
            _response(
                ToolCall(
                    id="decision",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "marts.order_totals",
                        "category": "transform_logic",
                        "explanation": "The count increases at the aggregation boundary.",
                        "evidence": [
                            {
                                "kind": "query",
                                "summary": "Five inputs versus 100 outputs",
                                "query": query,
                            },
                            {"kind": "lineage", "summary": "Lineage", "tool_call_id": "lineage"},
                        ],
                        "confidence": 0.9,
                    },
                )
            ),
        ]
    )
    session = FakeSession(_incident(incident_id))
    graph = build_rca_graph(
        lambda: session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        FakeRecorder(),  # type: ignore[arg-type]
        "test-reasoning",
    )
    context = _context(incident_id).model_copy(update={"reconciliations": (check,)})
    outcome = graph.invoke({"incident_id": incident_id, "run_id": new_id(), "context": context})[
        "result"
    ]

    assert outcome.outcome == "accepted"
    assert tools.sql_calls == [query, query]
    assert '"rows":[[5,100]]' in provider.requests[0].messages[1].content
    assert SUBMIT_HYPOTHESIS_TOOL not in {tool.name for tool in provider.requests[0].tools}
    assert {tool.name for tool in provider.requests[1].tools} == {
        SUBMIT_HYPOTHESIS_TOOL,
        ESCALATE_INCIDENT_TOOL,
    }


def test_rca_graph_escalates_when_evidence_fails_verification() -> None:
    incident_id = new_id()
    run_id = new_id()
    sql = "SELECT count(*) FROM raw.orders"
    tools = StubTools(
        {sql: RunSqlOutput(columns=("cnt",), rows=((10,),), truncated=False, elapsed_ms=1.0)}
    )
    recorder = FakeRecorder()
    incident = _incident(incident_id)
    fake_session = FakeSession(incident)

    provider = ScriptedProvider(
        [
            _response(
                ToolCall(
                    id="tc_hyp",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "source.orders",
                        "category": "schema_change",
                        "explanation": "Fabricated query result.",
                        "evidence": [
                            {
                                "kind": "query",
                                "summary": "Claimed 999 rows",
                                "query": sql,
                                "result_digest": "wrong-digest",
                            },
                            {"kind": "lineage", "summary": "source.orders -> raw.orders"},
                        ],
                        "confidence": 0.9,
                    },
                )
            )
        ]
    )

    graph = build_rca_graph(
        lambda: fake_session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
        min_confidence=0.5,
    )
    final = graph.invoke(
        {
            "incident_id": incident_id,
            "run_id": run_id,
            "context": _context(incident_id),
            "messages": [],
            "pending_tool_calls": [],
            "query_digests": {},
        }
    )

    result = final["result"]
    assert result.outcome == "escalated"
    assert result.escalation_reason == "insufficient_valid_evidence"
    assert incident.status == "escalated"
    assert recorder.finished[-1][1] == "escalated"


@pytest.mark.parametrize("tool_name", [SUBMIT_HYPOTHESIS_TOOL, ESCALATE_INCIDENT_TOOL])
def test_rca_graph_escalates_invalid_terminal_decisions(tool_name: str) -> None:
    incident_id = new_id()
    incident = _incident(incident_id)
    session = FakeSession(incident)
    recorder = FakeRecorder()
    graph = build_rca_graph(
        lambda: session,  # type: ignore[arg-type]
        ScriptedProvider([_response(ToolCall(id="invalid", name=tool_name, arguments={}))]),
        StubTools({}),  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
    )
    result = graph.invoke(
        {"incident_id": incident_id, "run_id": new_id(), "context": _context(incident_id)}
    )["result"]
    assert result.escalation_reason == "invalid_model_decision"
    assert incident.status == "escalated"


def test_rca_graph_escalates_when_model_requests_escalation() -> None:
    incident_id = new_id()
    run_id = new_id()
    tools = StubTools({})
    recorder = FakeRecorder()
    incident = _incident(incident_id)
    fake_session = FakeSession(incident)

    provider = ScriptedProvider(
        [
            _response(
                ToolCall(
                    id="tc_esc",
                    name=ESCALATE_INCIDENT_TOOL,
                    arguments={"reason": "Insufficient telemetry to separate upstream from dbt."},
                )
            )
        ]
    )

    graph = build_rca_graph(
        lambda: fake_session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
    )
    final = graph.invoke(
        {
            "incident_id": incident_id,
            "run_id": run_id,
            "context": _context(incident_id),
            "messages": [],
            "pending_tool_calls": [],
            "query_digests": {},
        }
    )

    result = final["result"]
    assert result.outcome == "escalated"
    assert "Insufficient telemetry" in (result.escalation_reason or "")
    assert incident.status == "escalated"
    assert recorder.finished[-1][1] == "escalated"


def test_rca_graph_exposes_tool_call_id_and_distinguishes_origin_from_raw_symptom() -> None:
    incident_id = new_id()
    run_id = new_id()
    sql = "SELECT max(created_at) AS latest_ts FROM raw.payments"
    sql_out = RunSqlOutput(
        columns=("latest_ts",),
        rows=(("2026-01-01T10:00:00+00:00",),),
        truncated=False,
        elapsed_ms=1.0,
    )
    tools = StubTools({sql: sql_out})
    recorder = FakeRecorder()
    incident = _incident(incident_id)
    fake_session = FakeSession(incident)
    seen_requests: list[LLMRequest] = []

    class CapturingProvider(ScriptedProvider):
        def complete(self, request: LLMRequest) -> LLMResponse:
            seen_requests.append(request)
            return super().complete(request)

    provider = CapturingProvider(
        [
            _response(
                ToolCall(
                    id="call_lin_1", name="get_lineage", arguments={"node_id": "raw.payments"}
                ),
                ToolCall(id="call_sql_1", name="run_sql_readonly", arguments={"query": sql}),
            ),
            _response(
                ToolCall(
                    id="call_submit_1",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "source.payments",
                        "category": "late_data",
                        "explanation": (
                            "Latest payment timestamp stalled in raw.payments, originating in "
                            "the upstream source.payments feed."
                        ),
                        "evidence": [
                            {
                                "kind": "lineage",
                                "summary": "Upstream source feeds raw landing table.",
                                "tool_call_id": "call_lin_1",
                            },
                            {
                                "kind": "query",
                                "summary": "Latest timestamp lagged behind current tick.",
                                "query": sql,
                            },
                        ],
                        "confidence": 0.85,
                        "alternatives": ["raw.payments"],
                    },
                )
            ),
        ]
    )

    graph = build_rca_graph(
        lambda: fake_session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
        min_confidence=0.5,
    )
    final = graph.invoke(
        {
            "incident_id": incident_id,
            "run_id": run_id,
            "context": _context(incident_id),
            "messages": [],
            "pending_tool_calls": [],
            "query_digests": {},
        }
    )

    # Second LLM request must expose exact tool_call_id headers on tool_result messages.
    tool_texts = [
        block["content"]
        for msg in seen_requests[1].messages
        if isinstance(msg.content, list)
        for block in msg.content
        if block.get("type") == "tool_result"
    ]
    assert any(text.startswith("tool_call_id: call_lin_1\n") for text in tool_texts)
    assert any(text.startswith("tool_call_id: call_sql_1\n") for text in tool_texts)

    result = final["result"]
    assert result.outcome == "accepted"
    assert result.hypothesis is not None
    assert result.hypothesis.root_node == "source.payments"
    assert result.hypothesis.category == "late_data"
    assert result.hypothesis.alternatives == ["raw.payments"]
    assert all(item.valid is True for item in result.hypothesis.evidence)


def test_rca_graph_rules_out_competing_upstream_cause_for_downstream_transform_logic() -> None:
    incident_id = new_id()
    run_id = new_id()
    sql_raw = "SELECT count(*) AS cnt, count(distinct order_id) AS uniq FROM raw.orders"
    sql_mart = "SELECT sum(order_count) AS mart_orders FROM marts.daily_revenue"
    tools = StubTools(
        {
            sql_raw: RunSqlOutput(
                columns=("cnt", "uniq"), rows=((500, 500),), truncated=False, elapsed_ms=1.0
            ),
            sql_mart: RunSqlOutput(
                columns=("mart_orders",), rows=((50000,),), truncated=False, elapsed_ms=1.0
            ),
        }
    )
    recorder = FakeRecorder()
    incident = _incident(incident_id)
    fake_session = FakeSession(incident)

    provider = ScriptedProvider(
        [
            _response(
                ToolCall(id="call_raw", name="run_sql_readonly", arguments={"query": sql_raw}),
                ToolCall(id="call_mart", name="run_sql_readonly", arguments={"query": sql_mart}),
            ),
            _response(
                ToolCall(
                    id="call_sub",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "marts.daily_revenue",
                        "category": "transform_logic",
                        "explanation": (
                            "raw.orders has unique order_ids (500/500), ruling out duplicate "
                            "ingestion, while marts.daily_revenue reports 50000 orders "
                            "(100x fanout)."
                        ),
                        "evidence": [
                            {
                                "kind": "query",
                                "summary": "raw.orders has 500 distinct order_ids (no duplicates).",
                                "query": sql_raw,
                            },
                            {
                                "kind": "query",
                                "summary": "marts.daily_revenue totals 50000 orders (join fanout).",
                                "query": sql_mart,
                            },
                        ],
                        "confidence": 0.9,
                        "alternatives": ["raw.orders"],
                    },
                )
            ),
        ]
    )

    graph = build_rca_graph(
        lambda: fake_session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
        min_confidence=0.5,
    )
    final = graph.invoke(
        {
            "incident_id": incident_id,
            "run_id": run_id,
            "context": _context(incident_id),
            "messages": [],
            "pending_tool_calls": [],
            "query_digests": {},
        }
    )

    result = final["result"]
    assert result.outcome == "accepted"
    assert result.hypothesis is not None
    assert result.hypothesis.root_node == "marts.daily_revenue"
    assert result.hypothesis.category == "transform_logic"
    assert all(item.valid is True for item in result.hypothesis.evidence)


def test_rca_graph_rejects_empty_observation_and_escalates_on_insufficient_evidence() -> None:
    incident_id = new_id()
    run_id = new_id()
    tools = StubTools({})
    recorder = FakeRecorder()
    incident = _incident(incident_id)
    fake_session = FakeSession(incident)

    provider = ScriptedProvider(
        [
            _response(
                ToolCall(id="call_lin", name="get_lineage", arguments={"node_id": "raw.orders"}),
                ToolCall(
                    id="call_chg_empty",
                    name="get_recent_changes",
                    arguments={"node_id": "raw.orders"},
                ),
            ),
            _response(
                ToolCall(
                    id="call_sub",
                    name=SUBMIT_HYPOTHESIS_TOOL,
                    arguments={
                        "root_node": "source.orders",
                        "category": "upstream_bug",
                        "explanation": "Citing empty change output should fail verification.",
                        "evidence": [
                            {
                                "kind": "lineage",
                                "summary": "source.orders -> raw.orders",
                                "tool_call_id": "call_lin",
                            },
                            {
                                "kind": "change",
                                "summary": "No changes found.",
                                "tool_call_id": "call_chg_empty",
                            },
                        ],
                        "confidence": 0.85,
                    },
                )
            ),
        ]
    )

    graph = build_rca_graph(
        lambda: fake_session,  # type: ignore[arg-type]
        provider,
        tools,  # type: ignore[arg-type]
        recorder,  # type: ignore[arg-type]
        "test-reasoning",
        min_confidence=0.5,
    )
    final = graph.invoke(
        {
            "incident_id": incident_id,
            "run_id": run_id,
            "context": _context(incident_id),
            "messages": [],
            "pending_tool_calls": [],
            "query_digests": {},
        }
    )

    result = final["result"]
    assert result.outcome == "escalated"
    assert result.escalation_reason == "insufficient_valid_evidence"
    assert result.verification is not None
    assert result.verification.valid_evidence_count == 1
    assert result.verification.invalid_evidence_count == 1
    assert result.verification.hypothesis.evidence[0].valid is True
    assert result.verification.hypothesis.evidence[1].valid is False
