"""Golden set loader and execution accuracy evaluation for the SQL agent (T-F4-12)."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from math import isclose
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from datapulse_core.interfaces import QueryResult, Warehouse

__all__ = [
    "DEFAULT_GOLDEN_PATH",
    "DEFAULT_SQL_ACCURACY_THRESHOLD",
    "GoldenQuestion",
    "GoldenSet",
    "SqlCategory",
    "SqlEvalMetrics",
    "SqlQuestionResult",
    "evaluate_sql_golden",
    "load_golden_questions",
    "results_match",
]

type SqlCategory = Literal["aggregation", "join", "date_filter", "window"]

DEFAULT_GOLDEN_PATH = Path(__file__).resolve().parents[1] / "sql_golden" / "questions.yaml"
DEFAULT_SQL_ACCURACY_THRESHOLD = 0.80
_FLOAT_ABS_TOL = 1e-4
_FLOAT_REL_TOL = 1e-4


class GoldenQuestion(BaseModel):
    """One natural-language question paired with its reference DuckDB SQL."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, Field(min_length=1)]
    category: SqlCategory
    ordered: bool = False
    question: Annotated[str, Field(min_length=1)]
    reference_sql: Annotated[str, Field(min_length=1)]


class GoldenSet(BaseModel):
    """Validated collection of SQL golden questions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    questions: tuple[GoldenQuestion, ...]


def load_golden_questions(path: Path = DEFAULT_GOLDEN_PATH) -> tuple[GoldenQuestion, ...]:
    """Load and validate the SQL golden set YAML file."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    parsed = GoldenSet.model_validate(raw)
    seen: set[str] = set()
    for item in parsed.questions:
        if item.id in seen:
            raise ValueError(f"duplicate golden question id: {item.id!r}")
        seen.add(item.id)
    return parsed.questions


@dataclass(frozen=True, slots=True)
class SqlQuestionResult:
    """Comparison outcome for one golden question."""

    question_id: str
    category: SqlCategory
    reference_sql: str
    candidate_sql: str | None
    matched: bool
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SqlEvalMetrics:
    """Aggregate execution accuracy across the SQL golden set."""

    total: int
    matched: int
    execution_accuracy: float
    by_category: dict[SqlCategory, float]
    threshold: float
    passed: bool
    results: tuple[SqlQuestionResult, ...]


def results_match(
    reference: QueryResult,
    candidate: QueryResult,
    *,
    ordered: bool = False,
) -> bool:
    """Compare two query results by values, tolerating float/Decimal differences.

    Column aliases are ignored (only column count and row values are compared).
    When `ordered` is False, rows are compared as multisets.
    """
    if len(reference.columns) != len(candidate.columns):
        return False
    if len(reference.rows) != len(candidate.rows):
        return False

    ref_rows = [_normalize_row(row) for row in reference.rows]
    cand_rows = [_normalize_row(row) for row in candidate.rows]

    if ordered:
        return all(_rows_equal(r, c) for r, c in zip(ref_rows, cand_rows, strict=True))

    # Multiset matching with numeric tolerance.
    remaining = list(cand_rows)
    for ref_row in ref_rows:
        match_idx = next(
            (idx for idx, cand_row in enumerate(remaining) if _rows_equal(ref_row, cand_row)),
            None,
        )
        if match_idx is None:
            return False
        remaining.pop(match_idx)
    return True


def evaluate_sql_golden(
    questions: Sequence[GoldenQuestion],
    warehouse: Warehouse,
    generate_sql: Callable[[GoldenQuestion], str | None],
    *,
    threshold: float = DEFAULT_SQL_ACCURACY_THRESHOLD,
) -> SqlEvalMetrics:
    """Execute reference and candidate SQL on `warehouse` and compute execution accuracy."""
    outcomes: list[SqlQuestionResult] = []
    category_totals: dict[SqlCategory, int] = {
        "aggregation": 0,
        "join": 0,
        "date_filter": 0,
        "window": 0,
    }
    category_matches: dict[SqlCategory, int] = {
        "aggregation": 0,
        "join": 0,
        "date_filter": 0,
        "window": 0,
    }

    for item in questions:
        category_totals[item.category] += 1
        ref_result = warehouse.query(item.reference_sql, limit=200)
        candidate_sql = generate_sql(item)
        if not candidate_sql:
            outcomes.append(
                SqlQuestionResult(
                    question_id=item.id,
                    category=item.category,
                    reference_sql=item.reference_sql,
                    candidate_sql=None,
                    matched=False,
                    error="no candidate SQL produced",
                )
            )
            continue
        try:
            cand_result = warehouse.query(candidate_sql, limit=200)
        except Exception as exc:
            outcomes.append(
                SqlQuestionResult(
                    question_id=item.id,
                    category=item.category,
                    reference_sql=item.reference_sql,
                    candidate_sql=candidate_sql,
                    matched=False,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
            continue

        matched = results_match(ref_result, cand_result, ordered=item.ordered)
        if matched:
            category_matches[item.category] += 1
        outcomes.append(
            SqlQuestionResult(
                question_id=item.id,
                category=item.category,
                reference_sql=item.reference_sql,
                candidate_sql=candidate_sql,
                matched=matched,
            )
        )

    total = len(outcomes)
    matched_count = sum(1 for r in outcomes if r.matched)
    accuracy = matched_count / total if total else 0.0
    by_category: dict[SqlCategory, float] = {
        cat: (category_matches[cat] / count if count else 0.0)
        for cat, count in category_totals.items()
    }
    return SqlEvalMetrics(
        total=total,
        matched=matched_count,
        execution_accuracy=accuracy,
        by_category=by_category,
        threshold=threshold,
        passed=accuracy >= threshold,
        results=tuple(outcomes),
    )


def _normalize_row(row: tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(_normalize_value(value) for value in row)


def _normalize_value(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    return value


def _rows_equal(left: tuple[Any, ...], right: tuple[Any, ...]) -> bool:
    if len(left) != len(right):
        return False
    for lv, rv in zip(left, right, strict=True):
        if isinstance(lv, float) and isinstance(rv, float):
            if not isclose(lv, rv, rel_tol=_FLOAT_REL_TOL, abs_tol=_FLOAT_ABS_TOL):
                return False
        elif lv != rv:
            return False
    return True
