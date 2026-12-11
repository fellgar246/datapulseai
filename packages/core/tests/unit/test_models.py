"""Tests for the shared domain vocabulary."""

from typing import Literal

import pytest
from pydantic import ValidationError

from datapulse_core.ids import new_id
from datapulse_core.models import (
    Citation,
    EvidenceItem,
    IncidentStatus,
    RootCauseHypothesis,
    Severity,
    literal_values,
)


@pytest.mark.unit
def test_literal_values_preserves_declaration_order() -> None:
    assert literal_values(Severity) == ("low", "medium", "high", "critical")
    assert literal_values(IncidentStatus)[0] == "open"


@pytest.mark.unit
@pytest.mark.parametrize("value", [int, Literal[1, 2], str])
def test_literal_values_rejects_non_string_literals(value: object) -> None:
    with pytest.raises(TypeError):
        literal_values(value)


@pytest.mark.unit
def test_root_cause_hypothesis_requires_valid_evidence_items() -> None:
    with pytest.raises(ValidationError):
        EvidenceItem(kind="query", summary="Missing SQL")
    with pytest.raises(ValidationError):
        EvidenceItem(kind="knowledge", summary="Missing citation")

    citation = Citation(document_id=new_id(), chunk_id=new_id(), title="Runbook")
    hypothesis = RootCauseHypothesis(
        root_node="source.orders",
        category="schema_change",
        explanation="Amount renamed to amount_cents.",
        evidence=[
            EvidenceItem(kind="query", summary="NULL count", query="SELECT 1", result_digest="abc"),
            EvidenceItem(kind="knowledge", summary="Prior incident", citation=citation),
        ],
        confidence=0.85,
    )
    assert hypothesis.root_node == "source.orders"
    assert len(hypothesis.evidence) == 2
