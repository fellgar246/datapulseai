"""Integration tests for HybridSearch (Postgres FTS + pgvector RRF)."""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, delete, event
from sqlalchemy.orm import Session

from datapulse_core.db.tables import EMBEDDING_DIM, Document
from datapulse_core.testing.postgres import Database
from datapulse_rag.embeddings import LocalEmbeddingProvider
from datapulse_rag.indexer import DocumentIndexer, DocumentInput
from datapulse_rag.search import HybridSearch

pytestmark = pytest.mark.integration


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def agent_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_agent")
    try:
        yield engine
    finally:
        engine.dispose()


class _AdversarialVectorEmbedder:
    """Ranks chunks containing `amount_cents` dead last by vector similarity."""

    dim: int = EMBEDDING_DIM

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            if "amount_cents" in text and len(text) > 20:
                # Target document chunk: opposite direction to query vector.
                vec[0] = -1.0
            else:
                # Query and all distractor chunks point in the exact same direction.
                vec[0] = 1.0
            vectors.append(vec)
        return vectors


def test_hybrid_search_executes_single_sql_and_surfaces_exact_term_in_top_3(
    api_engine: Engine, agent_engine: Engine
) -> None:
    embedder = _AdversarialVectorEmbedder()
    indexer = DocumentIndexer(embedder)
    published = datetime(2026, 2, 10, 8, 0, tzinfo=UTC)

    docs = [
        DocumentInput(
            source_path="knowledge/runbooks/schema_change_fts.md",
            doc_type="runbook",
            dataset_node_id="raw.orders",
            published_at=published,
            content=(
                "# Schema Change\n\n"
                "## Column Rename\n\n"
                "When upstream renames `amount` to `amount_cents`, staging sees 100% NULLs.\n"
            ),
        ),
        *[
            DocumentInput(
                source_path=f"knowledge/runbooks/distractor_{i}.md",
                doc_type="runbook",
                dataset_node_id="raw.payments",
                published_at=published,
                content=(
                    f"# Distractor {i}\n\n"
                    f"## Notes\n\n"
                    f"Routine operational guide {i} covering payment retries and latency.\n"
                ),
            )
            for i in range(6)
        ],
    ]

    with Session(api_engine) as session:
        session.execute(delete(Document))
        for doc in docs:
            indexer.index_document(session, doc)
        session.commit()

    executed_sql: list[str] = []

    def _capture(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        executed_sql.append(statement)

    searcher = HybridSearch(embedder, rrf_k=60, candidate_pool=20)
    event.listen(agent_engine, "before_cursor_execute", _capture)
    try:
        with Session(agent_engine) as session:
            hits = searcher.search(session, "amount_cents", limit=3)
    finally:
        event.remove(agent_engine, "before_cursor_execute", _capture)

    # Must execute exactly one SQL statement combining vector and FTS rankings.
    assert len(executed_sql) == 1
    assert "vector_ranked" in executed_sql[0]
    assert "fts_ranked" in executed_sql[0]

    # Even though vector search ranked the `amount_cents` chunk dead last, RRF puts it in top-3.
    assert len(hits) == 3
    target_hits = [
        h
        for h in hits
        if h.source_path == "knowledge/runbooks/schema_change_fts.md"
        and h.heading_path == ("Schema Change", "Column Rename")
    ]
    assert len(target_hits) == 1
    target_hit = target_hits[0]
    assert target_hit.fts_rank == 1
    assert target_hit.vector_rank is not None
    assert target_hit.vector_rank > 10
    assert target_hit.rrf_score > 0.0


def test_hybrid_search_filters_by_doc_type_and_dataset_and_handles_empty_query(
    api_engine: Engine, agent_engine: Engine
) -> None:
    embedder = LocalEmbeddingProvider()
    indexer = DocumentIndexer(embedder)

    with Session(api_engine) as session:
        indexer.index_document(
            session,
            DocumentInput(
                source_path="knowledge/contracts/orders_contract.md",
                doc_type="contract",
                dataset_node_id="raw.orders",
                content=(
                    "# Orders Contract\n\n## Currency\n\nAll USD orders report amount in USD.\n"
                ),
            ),
        )
        indexer.index_document(
            session,
            DocumentInput(
                source_path="knowledge/postmortems/inc_001.md",
                doc_type="postmortem",
                dataset_node_id="marts.daily_revenue",
                content="# Incident 001\n\n## Summary\n\nJoin fanout multiplied daily revenue.\n",
            ),
        )
        session.commit()

    searcher = HybridSearch(embedder)
    with Session(agent_engine) as session:
        assert searcher.search(session, "   ") == []

        contract_hits = searcher.search(
            session,
            "USD orders amount",
            limit=5,
            doc_types=["contract"],
            dataset_node_id="raw.orders",
        )
        assert contract_hits
        assert all(h.doc_type == "contract" for h in contract_hits)
        assert all(h.dataset_node_id == "raw.orders" for h in contract_hits)

        pm_hits = searcher.search(
            session,
            "join fanout daily revenue",
            limit=5,
            doc_types=["postmortem"],
        )
        assert pm_hits
        assert pm_hits[0].source_path == "knowledge/postmortems/inc_001.md"

    with pytest.raises(ValueError, match="limit"), Session(agent_engine) as session:
        searcher.search(session, "orders", limit=0)
