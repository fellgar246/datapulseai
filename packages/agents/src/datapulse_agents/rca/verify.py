"""Verify recorded evidence and recalculate hypothesis confidence."""

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from datapulse_agents.tools.models import RunSqlInput, RunSqlOutput
from datapulse_core.errors import DataPulseError
from datapulse_core.models import Citation, EvidenceItem, EvidenceKind, RootCauseHypothesis

__all__ = [
    "MIN_VALID_EVIDENCE",
    "QueryRunner",
    "VerificationResult",
    "query_result_digest",
    "verify_hypothesis",
]

MIN_VALID_EVIDENCE = 2
type ObservedEvidence = Mapping[str, tuple[EvidenceKind, str]]


def normalize_sql(query: str) -> str:
    """Remove framing whitespace without changing SQL string literals."""
    return query.strip().removesuffix(";").rstrip()


class QueryRunner(Protocol):
    """Subset of `AgentTools` required to re-execute query evidence."""

    def run_sql_readonly(self, request: RunSqlInput) -> RunSqlOutput: ...


def query_result_digest(output: RunSqlOutput) -> str:
    """Compute a deterministic SHA-256 digest of a SQL tool result, ignoring latency."""
    payload = {
        "columns": list(output.columns),
        "rows": [list(row) for row in output.rows],
        "truncated": output.truncated,
    }
    return result_digest(payload)


def result_digest(payload: object) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class VerificationResult(BaseModel):
    """Outcome of verifying every evidence item on a candidate hypothesis."""

    model_config = ConfigDict(frozen=True)

    hypothesis: RootCauseHypothesis
    accepted: bool
    valid_evidence_count: int = Field(ge=0)
    invalid_evidence_count: int = Field(ge=0)
    original_confidence: float = Field(ge=0.0, le=1.0)
    reason: str | None = None


def verify_hypothesis(
    hypothesis: RootCauseHypothesis,
    tools: QueryRunner,
    *,
    min_confidence: float = 0.5,
    observed: ObservedEvidence | None = None,
    citation_verifier: Callable[[Citation], bool] | None = None,
) -> VerificationResult:
    """Re-run every `query` evidence item, verify citations, and recalculate confidence.

    Query evidence whose `result_digest` is missing, does not match the re-executed
    query result, or fails to execute under SQL guardrails is marked `valid=False`.
    Knowledge evidence requires a `Citation` pointing to an existing `(document_id, chunk_id)`
    in the knowledge base; missing or nonexistent citations invalidate the evidence.
    When fewer than `MIN_VALID_EVIDENCE` items remain valid, or recalculated
    confidence drops below `min_confidence`, the hypothesis is not accepted.
    """
    checker = citation_verifier or getattr(tools, "verify_citation", None)
    verified: list[EvidenceItem] = []
    seen: set[tuple[EvidenceKind, str]] = set()
    for item in hypothesis.evidence:
        if item.kind == "query":
            valid_query = _verify_query_evidence(item, tools)
            source = (item.kind, normalize_sql(item.query)) if valid_query and item.query else None
        elif item.kind == "knowledge":
            source = _verify_knowledge_evidence(item, observed, checker)
        else:
            source = (observed or {}).get(item.tool_call_id or "")
        is_valid = source is not None and source[0] == item.kind and source not in seen
        if is_valid and source is not None:
            seen.add(source)
        verified.append(item.model_copy(update={"valid": is_valid}))

    total = len(verified)
    valid_count = sum(1 for item in verified if item.valid is True)
    invalid_count = total - valid_count

    if invalid_count == 0:
        recalculated = hypothesis.confidence
    else:
        recalculated = round(hypothesis.confidence * (valid_count / total), 4)

    updated = hypothesis.model_copy(update={"evidence": verified, "confidence": recalculated})

    if valid_count < MIN_VALID_EVIDENCE:
        accepted = False
        reason: str | None = "insufficient_valid_evidence"
    elif recalculated < min_confidence:
        accepted = False
        reason = "low_confidence"
    else:
        accepted = True
        reason = None

    return VerificationResult(
        hypothesis=updated,
        accepted=accepted,
        valid_evidence_count=valid_count,
        invalid_evidence_count=invalid_count,
        original_confidence=hypothesis.confidence,
        reason=reason,
    )


def _verify_knowledge_evidence(
    item: EvidenceItem,
    observed: ObservedEvidence | None,
    checker: Callable[[Citation], bool] | None,
) -> tuple[EvidenceKind, str] | None:
    if item.citation is None:
        return None
    if observed is not None and item.tool_call_id is not None:
        obs = observed.get(item.tool_call_id)
        if obs is None or obs[0] != "knowledge":
            return None
    if checker is None:
        return None
    try:
        exists = bool(checker(item.citation))
    except DataPulseError:
        return None
    if not exists:
        return None
    return ("knowledge", f"{item.citation.document_id}:{item.citation.chunk_id}")


def _verify_query_evidence(item: EvidenceItem, tools: QueryRunner) -> bool:
    if not item.query or not item.result_digest:
        return False
    try:
        output = tools.run_sql_readonly(RunSqlInput(query=item.query))
    except DataPulseError:
        return False
    return query_result_digest(output) == item.result_digest
