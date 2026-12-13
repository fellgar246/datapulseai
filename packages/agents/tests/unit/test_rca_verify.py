"""Unit tests for query evidence verification and confidence recalculation."""

import pytest
from pydantic import JsonValue, ValidationError

from datapulse_agents.rca.verify import query_result_digest, verify_hypothesis
from datapulse_agents.tools.models import RunSqlInput, RunSqlOutput
from datapulse_core.errors import InvalidInputError
from datapulse_core.ids import new_id
from datapulse_core.models import Citation, EvidenceItem, EvidenceKind, RootCauseHypothesis

pytestmark = pytest.mark.unit


class StubQueryRunner:
    def __init__(self, responses: dict[str, RunSqlOutput | Exception]) -> None:
        self._responses = responses
        self.executed: list[str] = []

    def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput:
        self.executed.append(request.query)
        response = self._responses[request.query]
        if isinstance(response, Exception):
            raise response
        return response


def _sql_output(*rows: tuple[JsonValue, ...], columns: tuple[str, ...] = ("cnt",)) -> RunSqlOutput:
    return RunSqlOutput(columns=columns, rows=rows, truncated=False, elapsed_ms=1.5)


def test_query_result_digest_ignores_elapsed_ms() -> None:
    first = RunSqlOutput(columns=("n",), rows=((42,),), truncated=False, elapsed_ms=1.0)
    second = RunSqlOutput(columns=("n",), rows=((42,),), truncated=False, elapsed_ms=99.9)
    assert query_result_digest(first) == query_result_digest(second)


def test_verify_accepts_hypothesis_when_all_query_digests_match() -> None:
    query = "SELECT count(*) FROM raw.orders WHERE amount IS NULL"
    output = _sql_output((120,))
    digest = query_result_digest(output)
    hypothesis = RootCauseHypothesis(
        root_node="source.orders",
        category="schema_change",
        explanation="Upstream renamed amount to amount_cents.",
        evidence=[
            EvidenceItem(
                kind="query", summary="120 NULL amounts", query=query, result_digest=digest
            ),
            EvidenceItem(
                kind="lineage", summary="raw.orders feeds staging.stg_orders", tool_call_id="edge"
            ),
        ],
        confidence=0.9,
    )
    runner = StubQueryRunner({query: output})

    result = verify_hypothesis(
        hypothesis, runner, min_confidence=0.5, observed={"edge": ("lineage", "edge-result")}
    )

    assert result.accepted is True
    assert result.reason is None
    assert result.valid_evidence_count == 2
    assert result.invalid_evidence_count == 0
    assert result.hypothesis.confidence == 0.9
    assert [item.valid for item in result.hypothesis.evidence] == [True, True]
    assert runner.executed == [query]


def test_verify_marks_mismatched_digest_invalid_and_rejects_under_two_valid() -> None:
    query = "SELECT count(*) FROM raw.orders WHERE amount IS NULL"
    runner = StubQueryRunner({query: _sql_output((0,))})
    hypothesis = RootCauseHypothesis(
        root_node="source.orders",
        category="schema_change",
        explanation="Upstream renamed amount to amount_cents.",
        evidence=[
            EvidenceItem(
                kind="query",
                summary="Claimed 120 NULL amounts",
                query=query,
                result_digest="stale-or-fabricated-digest",
            ),
            EvidenceItem(
                kind="lineage", summary="raw.orders feeds staging.stg_orders", tool_call_id="edge"
            ),
        ],
        confidence=0.9,
    )

    result = verify_hypothesis(
        hypothesis, runner, min_confidence=0.4, observed={"edge": ("lineage", "edge-result")}
    )

    assert result.accepted is False
    assert result.reason == "insufficient_valid_evidence"
    assert result.valid_evidence_count == 1
    assert result.invalid_evidence_count == 1
    assert [item.valid for item in result.hypothesis.evidence] == [False, True]
    assert result.hypothesis.confidence == 0.45


def test_verify_recalculates_confidence_and_rejects_below_threshold() -> None:
    good_q = "SELECT 1"
    bad_q = "SELECT 2"
    good_out = _sql_output((1,))
    runner = StubQueryRunner({good_q: good_out, bad_q: InvalidInputError("guardrail blocked")})
    hypothesis = RootCauseHypothesis(
        root_node="source.orders",
        category="schema_change",
        explanation="Schema drift detected.",
        evidence=[
            EvidenceItem(
                kind="query",
                summary="Valid query",
                query=good_q,
                result_digest=query_result_digest(good_out),
            ),
            EvidenceItem(
                kind="query",
                summary="Blocked query",
                query=bad_q,
                result_digest="digest",
            ),
            EvidenceItem(
                kind="change", summary="Observed schema diff on raw.orders", tool_call_id="schema"
            ),
        ],
        confidence=0.6,
    )

    result = verify_hypothesis(
        hypothesis, runner, min_confidence=0.5, observed={"schema": ("change", "schema-result")}
    )

    assert result.accepted is False
    assert result.reason == "low_confidence"
    assert result.valid_evidence_count == 2
    assert result.invalid_evidence_count == 1
    assert result.hypothesis.confidence == 0.4
    assert [item.valid for item in result.hypothesis.evidence] == [True, False, True]


def test_verify_marks_missing_result_digest_invalid() -> None:
    query = "SELECT 1"
    runner = StubQueryRunner({query: _sql_output((1,))})
    hypothesis = RootCauseHypothesis(
        root_node="source.orders",
        category="upstream_bug",
        explanation="Upstream bug.",
        evidence=[
            EvidenceItem(kind="query", summary="Missing digest", query=query, result_digest=None),
            EvidenceItem(kind="check", summary="Check failed"),
        ],
        confidence=0.8,
    )

    result = verify_hypothesis(hypothesis, runner)

    assert result.accepted is False
    assert result.reason == "insufficient_valid_evidence"
    assert result.hypothesis.evidence[0].valid is False
    assert runner.executed == []


def test_rejects_unobserved_mislabeled_and_duplicate_evidence() -> None:
    hypothesis = RootCauseHypothesis(
        root_node="raw.orders",
        category="schema_change",
        explanation="An upstream feed changed.",
        evidence=[
            EvidenceItem(kind="lineage", summary="Observed lineage", tool_call_id="one"),
            EvidenceItem(kind="lineage", summary="The same result", tool_call_id="two"),
            EvidenceItem(kind="profile", summary="Wrong kind", tool_call_id="one"),
            EvidenceItem(kind="check", summary="Unobserved", tool_call_id="unknown", valid=True),
        ],
        confidence=0.95,
    )
    result = verify_hypothesis(
        hypothesis,
        StubQueryRunner({}),
        observed={"one": ("lineage", "same"), "two": ("lineage", "same")},
    )
    assert result.reason == "insufficient_valid_evidence"
    assert [item.valid for item in result.hypothesis.evidence] == [True, False, False, False]


def test_knowledge_evidence_requires_existing_citation() -> None:
    doc_id = new_id()
    valid_chunk_id = new_id()
    missing_chunk_id = new_id()
    valid_citation = Citation(
        document_id=doc_id, chunk_id=valid_chunk_id, title="Schema Change Runbook"
    )
    missing_citation = Citation(
        document_id=doc_id, chunk_id=missing_chunk_id, title="Schema Change Runbook"
    )
    observed: dict[str, tuple[EvidenceKind, str]] = {
        "lin_1": ("lineage", "digest_lin"),
        "kb_1": ("knowledge", "digest_kb"),
    }

    def checker(citation: Citation) -> bool:
        return citation.document_id == doc_id and citation.chunk_id == valid_chunk_id

    # Valid knowledge citation + valid lineage -> accepted.
    good = RootCauseHypothesis(
        root_node="source.orders",
        category="schema_change",
        explanation="Runbook confirms amount_cents rename pattern.",
        evidence=[
            EvidenceItem(
                kind="lineage", summary="raw.orders -> staging.stg_orders", tool_call_id="lin_1"
            ),
            EvidenceItem(
                kind="knowledge",
                summary="Schema change runbook documents amount_cents rename.",
                tool_call_id="kb_1",
                citation=valid_citation,
            ),
        ],
        confidence=0.85,
    )
    accepted = verify_hypothesis(
        good, StubQueryRunner({}), observed=observed, citation_verifier=checker
    )
    assert accepted.accepted is True
    assert [e.valid for e in accepted.hypothesis.evidence] == [True, True]

    # Missing citation on knowledge evidence -> rejected at model validation.
    with pytest.raises(ValidationError, match="knowledge evidence requires a citation"):
        EvidenceItem(
            kind="knowledge",
            summary="Runbook claim without citation.",
            tool_call_id="kb_1",
            citation=None,
        )

    # Citation pointing to a nonexistent chunk -> invalidated.
    bad_cit = good.model_copy(
        update={
            "evidence": [
                good.evidence[0],
                EvidenceItem(
                    kind="knowledge",
                    summary="Fabricated chunk citation.",
                    tool_call_id="kb_1",
                    citation=missing_citation,
                ),
            ]
        }
    )
    rejected_nonexistent = verify_hypothesis(
        bad_cit, StubQueryRunner({}), observed=observed, citation_verifier=checker
    )
    assert rejected_nonexistent.accepted is False
    assert rejected_nonexistent.reason == "insufficient_valid_evidence"
    assert [e.valid for e in rejected_nonexistent.hypothesis.evidence] == [True, False]
