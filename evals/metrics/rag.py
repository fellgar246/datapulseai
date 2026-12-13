"""RAG retrieval recall@5 metrics and RCA with/without `search_knowledge` comparison."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import yaml
from evals.metrics.rca import RcaEvalReport
from pydantic import BaseModel, ConfigDict, Field

from datapulse_rag.search import SearchHit

__all__ = [
    "DEFAULT_RAG_GOLDEN_PATH",
    "DEFAULT_RAG_RECALL_THRESHOLD",
    "RagEvalReport",
    "RagGoldenQuestion",
    "RagQuestionResult",
    "RcaKnowledgeComparison",
    "compare_rca_with_without_knowledge",
    "evaluate_rag_golden",
    "load_rag_golden",
]

DEFAULT_RAG_GOLDEN_PATH = Path(__file__).resolve().parents[1] / "rag_golden" / "questions.yaml"
DEFAULT_RAG_RECALL_THRESHOLD = 0.85

RagCategory = Literal["runbook", "contract", "dbt_doc", "postmortem"]


class RagGoldenQuestion(BaseModel):
    """One labeled retrieval test case expecting specific knowledge documents/headings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: Annotated[str, Field(min_length=1)]
    category: RagCategory
    query: Annotated[str, Field(min_length=1)]
    expected_source_paths: tuple[str, ...]
    expected_heading: str | None = None


class _GoldenFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = 1
    questions: tuple[RagGoldenQuestion, ...]


def load_rag_golden(path: Path = DEFAULT_RAG_GOLDEN_PATH) -> tuple[RagGoldenQuestion, ...]:
    """Load and validate the 30-question RAG golden set YAML."""
    parsed = _GoldenFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    return parsed.questions


@dataclass(frozen=True, slots=True)
class RagQuestionResult:
    """Scored recall@k outcome for one RAG golden question."""

    question_id: str
    category: RagCategory
    query: str
    hit: bool
    rank: int | None
    top_source_paths: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RagEvalReport:
    """Full RAG recall@k evaluation report with per-category breakdown."""

    total: int
    hits: int
    k: int
    recall_at_k: float
    threshold: float
    passed: bool
    by_category: dict[str, float]
    results: tuple[RagQuestionResult, ...]

    def markdown(self, comparison: "RcaKnowledgeComparison | None" = None) -> str:
        """Render Markdown summary including optional RCA with/without knowledge comparison."""
        status = "PASSED" if self.passed else "FAILED"
        lines = [
            "# RAG Evaluation Report",
            "",
            f"Status: {status}. Recall@{self.k}: {self.recall_at_k:.2%} "
            f"({self.hits}/{self.total}), threshold ≥ {self.threshold:.0%}.",
            "",
            "| Category | Recall@" + str(self.k) + " |",
            "|---|---:|",
        ]
        for cat, score in sorted(self.by_category.items()):
            lines.append(f"| `{cat}` | {score:.2%} |")
        if comparison is not None:
            lines.extend(["", comparison.markdown().strip()])
        return "\n".join(lines) + "\n"


def evaluate_rag_golden(
    questions: Sequence[RagGoldenQuestion],
    search_fn: Callable[[str, int], Sequence[SearchHit]],
    *,
    k: int = 5,
    threshold: float = DEFAULT_RAG_RECALL_THRESHOLD,
) -> RagEvalReport:
    """Evaluate retrieval `recall@k` over `questions` against `search_fn(query, k)`."""
    if k <= 0:
        raise ValueError("k must be positive")
    results: list[RagQuestionResult] = []
    by_cat_hits: dict[str, list[bool]] = defaultdict(list)

    for q in questions:
        retrieved = list(search_fn(q.query, k))[:k]
        expected_paths = set(q.expected_source_paths)
        matched_rank: int | None = None
        for idx, hit in enumerate(retrieved, start=1):
            if hit.source_path not in expected_paths:
                continue
            if q.expected_heading is None or q.expected_heading in hit.heading_path:
                matched_rank = idx
                break
        is_hit = matched_rank is not None
        results.append(
            RagQuestionResult(
                question_id=q.id,
                category=q.category,
                query=q.query,
                hit=is_hit,
                rank=matched_rank,
                top_source_paths=tuple(h.source_path for h in retrieved),
            )
        )
        by_cat_hits[q.category].append(is_hit)

    total = len(results)
    hit_count = sum(1 for r in results if r.hit)
    recall = hit_count / total if total else 0.0
    by_category = {
        cat: sum(1 for flag in flags if flag) / len(flags)
        for cat, flags in sorted(by_cat_hits.items())
    }
    return RagEvalReport(
        total=total,
        hits=hit_count,
        k=k,
        recall_at_k=recall,
        threshold=threshold,
        passed=recall >= threshold,
        by_category=by_category,
        results=tuple(results),
    )


@dataclass(frozen=True, slots=True)
class RcaKnowledgeComparison:
    """Side-by-side comparison of RCA metrics without vs. with `search_knowledge`."""

    baseline_top1: float
    with_knowledge_top1: float
    delta_top1: float
    baseline_top3: float
    with_knowledge_top3: float
    delta_top3: float
    baseline_faithfulness: float
    with_knowledge_faithfulness: float
    delta_faithfulness: float

    def markdown(self) -> str:
        """Render a Markdown table comparing RCA without vs. with `search_knowledge`."""
        return "\n".join(
            [
                "## RCA Comparison: Without vs. With `search_knowledge`",
                "",
                "| Metric | Without `search_knowledge` | With `search_knowledge` | Delta |",
                "|---|---:|---:|---:|",
                f"| Top-1 accuracy | {self.baseline_top1:.2%} | {self.with_knowledge_top1:.2%} "
                f"| {self.delta_top1:+.2%} |",
                f"| Top-3 accuracy | {self.baseline_top3:.2%} | {self.with_knowledge_top3:.2%} "
                f"| {self.delta_top3:+.2%} |",
                f"| Mean faithfulness | {self.baseline_faithfulness:.2%} "
                f"| {self.with_knowledge_faithfulness:.2%} | {self.delta_faithfulness:+.2%} |",
                "",
            ]
        )


def compare_rca_with_without_knowledge(
    without_knowledge: RcaEvalReport,
    with_knowledge: RcaEvalReport,
) -> RcaKnowledgeComparison:
    """Compute deltas between an RCA benchmark run without and with `search_knowledge`."""
    return RcaKnowledgeComparison(
        baseline_top1=without_knowledge.top1_accuracy,
        with_knowledge_top1=with_knowledge.top1_accuracy,
        delta_top1=with_knowledge.top1_accuracy - without_knowledge.top1_accuracy,
        baseline_top3=without_knowledge.top3_accuracy,
        with_knowledge_top3=with_knowledge.top3_accuracy,
        delta_top3=with_knowledge.top3_accuracy - without_knowledge.top3_accuracy,
        baseline_faithfulness=without_knowledge.mean_faithfulness,
        with_knowledge_faithfulness=with_knowledge.mean_faithfulness,
        delta_faithfulness=with_knowledge.mean_faithfulness - without_knowledge.mean_faithfulness,
    )
