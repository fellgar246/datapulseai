"""Unit tests for the 30-question RAG golden set and RCA knowledge comparison."""

import pytest
from evals.metrics.rag import (
    DEFAULT_RAG_RECALL_THRESHOLD,
    compare_rca_with_without_knowledge,
    evaluate_rag_golden,
    load_rag_golden,
)
from evals.metrics.rca import RcaEvalReport

from datapulse_core.ids import new_id
from datapulse_rag.search import SearchHit

pytestmark = pytest.mark.unit


def test_rag_golden_set_has_30_unique_questions_covering_all_corpus_types() -> None:
    questions = load_rag_golden()
    assert len(questions) == 30
    assert len({q.id for q in questions}) == 30
    assert {q.category for q in questions} == {"runbook", "contract", "dbt_doc"}
    for q in questions:
        assert q.expected_source_paths


def test_evaluate_rag_golden_and_rca_comparison_report() -> None:
    questions = load_rag_golden()[:4]

    def fake_search(query: str, k: int) -> list[SearchHit]:
        matching = next((q for q in questions if q.query == query), None)
        assert matching is not None
        heading = ("Root", matching.expected_heading) if matching.expected_heading else ("Root",)
        return [
            SearchHit(
                chunk_id=new_id(),
                document_id=new_id(),
                source_path=matching.expected_source_paths[0],
                title="Doc",
                doc_type=matching.category,
                heading_path=heading,
                content=query,
                dataset_node_id=None,
                published_at=None,
                rrf_score=0.03,
                vector_rank=1,
                fts_rank=1,
            )
        ][:k]

    report = evaluate_rag_golden(
        questions, fake_search, k=5, threshold=DEFAULT_RAG_RECALL_THRESHOLD
    )
    assert report.total == 4
    assert report.hits == 4
    assert report.recall_at_k == 1.0
    assert report.passed is True

    without_kb = RcaEvalReport(
        trials=21,
        top1_accuracy=0.6667,
        top3_accuracy=0.6667,
        mean_faithfulness=0.8379,
        mean_cost_usd=0.014,
        p95_latency_s=6.7,
        by_scenario={},
        checks={},
        passed=False,
        results=(),
    )
    with_kb = RcaEvalReport(
        trials=21,
        top1_accuracy=0.8095,
        top3_accuracy=0.9048,
        mean_faithfulness=0.9100,
        mean_cost_usd=0.016,
        p95_latency_s=7.1,
        by_scenario={},
        checks={},
        passed=True,
        results=(),
    )
    comparison = compare_rca_with_without_knowledge(without_kb, with_kb)
    assert comparison.delta_top1 == pytest.approx(0.8095 - 0.6667)
    assert comparison.delta_top3 == pytest.approx(0.9048 - 0.6667)

    md = report.markdown(comparison=comparison)
    assert "Recall@5: 100.00%" in md
    assert "Without `search_knowledge`" in md
    assert "With `search_knowledge`" in md
