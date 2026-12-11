"""Load warehouse catalog metadata and select only the tables relevant to a question."""

import re
from collections.abc import Sequence
from typing import Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_agents.sql.models import CatalogColumn, CatalogTable
from datapulse_core.db.tables import Dataset, DatasetColumn

__all__ = ["DEFAULT_MAX_TABLES", "load_catalog", "select_relevant_tables"]

DEFAULT_MAX_TABLES = 6
_QUERYABLE_LAYERS = ("raw", "staging", "marts")
_LAYER_RANK = {"marts": 0, "staging": 1, "raw": 2}
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "con",
        "de",
        "del",
        "el",
        "en",
        "for",
        "from",
        "get",
        "give",
        "how",
        "in",
        "is",
        "la",
        "las",
        "list",
        "los",
        "many",
        "me",
        "of",
        "on",
        "or",
        "para",
        "per",
        "por",
        "que",
        "return",
        "select",
        "show",
        "table",
        "tables",
        "that",
        "the",
        "to",
        "what",
        "which",
        "with",
    }
)


def load_catalog(session: Session) -> tuple[CatalogTable, ...]:
    """Load queryable (`raw`, `staging`, `marts`) datasets and their columns from metadata."""
    datasets = list(
        session.scalars(
            select(Dataset)
            .where(Dataset.layer.in_(_QUERYABLE_LAYERS))
            .order_by(Dataset.node_id.asc())
        )
    )
    if not datasets:
        return ()

    dataset_ids = [ds.id for ds in datasets]
    columns_by_dataset: dict[object, list[CatalogColumn]] = {ds.id: [] for ds in datasets}
    for col in session.scalars(
        select(DatasetColumn)
        .where(DatasetColumn.dataset_id.in_(dataset_ids))
        .order_by(DatasetColumn.dataset_id, DatasetColumn.ordinal.asc(), DatasetColumn.name.asc())
    ):
        columns_by_dataset[col.dataset_id].append(CatalogColumn.model_validate(col))

    return tuple(
        CatalogTable(
            node_id=ds.node_id,
            layer=cast(Literal["raw", "staging", "marts"], ds.layer),
            name=ds.name,
            description=ds.description,
            tags=tuple(ds.tags or ()),
            columns=tuple(columns_by_dataset[ds.id]),
        )
        for ds in datasets
    )


def select_relevant_tables(
    question: str,
    tables: Sequence[CatalogTable],
    *,
    max_tables: int = DEFAULT_MAX_TABLES,
) -> tuple[CatalogTable, ...]:
    """Pick the most relevant catalog tables by name, description, tags, and columns."""
    if not tables or max_tables <= 0:
        return ()

    q_lower = question.lower()
    q_tokens = _tokens(question)

    scored: list[tuple[int, int, str, CatalogTable]] = []
    for table in tables:
        score = _score_table(q_lower, q_tokens, table)
        if score > 0:
            scored.append((score, _LAYER_RANK.get(table.layer, 9), table.node_id, table))

    if scored:
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        return tuple(item[3] for item in scored[:max_tables])

    fallback = sorted(tables, key=lambda t: (_LAYER_RANK.get(t.layer, 9), t.node_id))
    return tuple(fallback[:max_tables])


def _score_table(q_lower: str, q_tokens: frozenset[str], table: CatalogTable) -> int:
    score = 0
    if table.node_id.lower() in q_lower or table.name.lower() in q_lower:
        score += 10

    name_tokens = _tokens(f"{table.node_id} {table.name}")
    score += 4 * len(q_tokens & name_tokens)

    desc_text = " ".join(part for part in (table.description or "", *table.tags) if part)
    if desc_text:
        score += 3 * len(q_tokens & _tokens(desc_text))

    col_tokens: set[str] = set()
    for col in table.columns:
        col_tokens.update(_tokens(col.name))
        if col.description:
            col_tokens.update(_tokens(col.description))
    score += len(q_tokens & col_tokens)
    return score


def _tokens(text: str) -> frozenset[str]:
    result: set[str] = set()
    for raw in _TOKEN_RE.findall(text.lower()):
        if len(raw) < 2 or raw in _STOP_WORDS:
            continue
        result.add(raw)
        if len(raw) > 3 and raw.endswith("s") and not raw.endswith("ss"):
            result.add(raw[:-1])
    return frozenset(result)
