"""Hybrid knowledge search combining Postgres full-text and pgvector via RRF."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from datapulse_core.db.tables import EMBEDDING_DIM
from datapulse_core.interfaces import EmbeddingProvider
from datapulse_rag.chunker import DocType

__all__ = ["HYBRID_SEARCH_SQL", "HybridSearch", "SearchHit"]

HYBRID_SEARCH_SQL = text(
    """
    WITH filtered AS (
        SELECT
            c.id AS chunk_id,
            c.document_id,
            d.source_path,
            d.title,
            d.doc_type,
            c.heading_path,
            c.content,
            d.dataset_node_id,
            d.published_at,
            c.embedding,
            c.search_vector
        FROM doc_chunks AS c
        INNER JOIN documents AS d ON d.id = c.document_id
        WHERE (:all_doc_types OR d.doc_type = ANY(:doc_types))
          AND (CAST(:dataset_node_id AS text) IS NULL OR d.dataset_node_id = :dataset_node_id)
    ),
    vector_ranked AS (
        SELECT
            chunk_id,
            ROW_NUMBER() OVER (
                ORDER BY embedding <=> CAST(:query_vec AS vector), chunk_id
            ) AS vector_rank
        FROM filtered
        WHERE embedding IS NOT NULL
        ORDER BY embedding <=> CAST(:query_vec AS vector), chunk_id
        LIMIT :pool
    ),
    fts_ranked AS (
        SELECT
            chunk_id,
            ROW_NUMBER() OVER (
                ORDER BY ts_rank_cd(search_vector, plainto_tsquery('english', :query_text)) DESC,
                         chunk_id
            ) AS fts_rank
        FROM filtered
        WHERE search_vector @@ plainto_tsquery('english', :query_text)
        ORDER BY ts_rank_cd(search_vector, plainto_tsquery('english', :query_text)) DESC,
                 chunk_id
        LIMIT :pool
    ),
    fused AS (
        SELECT
            COALESCE(v.chunk_id, f.chunk_id) AS chunk_id,
            v.vector_rank,
            f.fts_rank,
            CAST(
                COALESCE(1.0 / (:rrf_k + v.vector_rank), 0.0)
                + COALESCE(1.0 / (:rrf_k + f.fts_rank), 0.0)
                AS double precision
            ) AS rrf_score
        FROM vector_ranked AS v
        FULL OUTER JOIN fts_ranked AS f ON v.chunk_id = f.chunk_id
    )
    SELECT
        flt.chunk_id,
        flt.document_id,
        flt.source_path,
        flt.title,
        flt.doc_type,
        flt.heading_path,
        flt.content,
        flt.dataset_node_id,
        flt.published_at,
        fused.rrf_score,
        fused.vector_rank,
        fused.fts_rank
    FROM fused
    INNER JOIN filtered AS flt ON flt.chunk_id = fused.chunk_id
    ORDER BY fused.rrf_score DESC, fused.fts_rank ASC NULLS LAST, flt.chunk_id ASC
    LIMIT :limit
    """
)


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One ranked chunk returned by hybrid full-text + vector search."""

    chunk_id: UUID
    document_id: UUID
    source_path: str
    title: str
    doc_type: str
    heading_path: tuple[str, ...]
    content: str
    dataset_node_id: str | None
    published_at: datetime | None
    rrf_score: float
    vector_rank: int | None
    fts_rank: int | None


class HybridSearch:
    """Execute single-query Postgres full-text + pgvector Reciprocal Rank Fusion."""

    def __init__(
        self,
        embedder: EmbeddingProvider,
        *,
        rrf_k: int = 60,
        candidate_pool: int = 40,
    ) -> None:
        if embedder.dim != EMBEDDING_DIM:
            raise ValueError(
                f"embedder dimension {embedder.dim} does not match schema dimension {EMBEDDING_DIM}"
            )
        if rrf_k <= 0:
            raise ValueError("rrf_k must be positive")
        if candidate_pool <= 0:
            raise ValueError("candidate_pool must be positive")
        self._embedder = embedder
        self._rrf_k = rrf_k
        self._candidate_pool = candidate_pool

    def search(
        self,
        session: Session,
        query: str,
        *,
        limit: int = 5,
        doc_types: Sequence[DocType] | None = None,
        dataset_node_id: str | None = None,
    ) -> list[SearchHit]:
        """Search indexed chunks combining vector and full-text ranking in one SQL query."""
        if limit <= 0:
            raise ValueError("limit must be positive")
        cleaned = query.strip()
        if not cleaned:
            return []

        [vector] = self._embedder.embed([cleaned])
        if len(vector) != EMBEDDING_DIM:
            raise ValueError(
                f"expected query vector of dimension {EMBEDDING_DIM}, got {len(vector)}"
            )
        vector_literal = "[" + ",".join(repr(float(c)) for c in vector) + "]"
        types_list = list(doc_types) if doc_types else []

        rows = session.execute(
            HYBRID_SEARCH_SQL,
            {
                "all_doc_types": len(types_list) == 0,
                "doc_types": types_list,
                "dataset_node_id": dataset_node_id,
                "query_vec": vector_literal,
                "query_text": cleaned,
                "pool": max(self._candidate_pool, limit),
                "rrf_k": self._rrf_k,
                "limit": limit,
            },
        ).all()

        return [
            SearchHit(
                chunk_id=row.chunk_id,
                document_id=row.document_id,
                source_path=row.source_path,
                title=row.title,
                doc_type=row.doc_type,
                heading_path=tuple(row.heading_path),
                content=row.content,
                dataset_node_id=row.dataset_node_id,
                published_at=row.published_at,
                rrf_score=float(row.rrf_score),
                vector_rank=int(row.vector_rank) if row.vector_rank is not None else None,
                fts_rank=int(row.fts_rank) if row.fts_rank is not None else None,
            )
            for row in rows
        ]
