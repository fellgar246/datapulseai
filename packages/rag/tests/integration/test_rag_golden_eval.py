"""Integration test running the 30-question RAG golden set against real Postgres + pgvector."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from evals.metrics.rag import (
    DEFAULT_RAG_RECALL_THRESHOLD,
    evaluate_rag_golden,
    load_rag_golden,
)
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Document
from datapulse_core.testing.postgres import Database
from datapulse_rag.embeddings import LocalEmbeddingProvider
from datapulse_rag.indexer import DocumentIndexer
from datapulse_rag.search import HybridSearch
from datapulse_rag.sources import index_initial_corpus

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[4]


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


def test_rag_golden_set_meets_recall_at_5_threshold_on_real_corpus(
    api_engine: Engine, agent_engine: Engine
) -> None:
    embedder = LocalEmbeddingProvider()
    indexer = DocumentIndexer(embedder)

    with Session(api_engine) as session:
        session.execute(delete(Document))
        index_initial_corpus(
            session,
            indexer,
            knowledge_dir=ROOT / "knowledge",
            dbt_project_dir=ROOT / "pipelines" / "dbt_shopflow",
        )
        session.commit()

    searcher = HybridSearch(embedder)
    questions = load_rag_golden()
    assert len(questions) == 30

    with Session(agent_engine) as session:
        report = evaluate_rag_golden(
            questions,
            lambda query, k: searcher.search(session, query, limit=k),
            k=5,
            threshold=DEFAULT_RAG_RECALL_THRESHOLD,
        )

    assert report.total == 30
    assert report.recall_at_k >= DEFAULT_RAG_RECALL_THRESHOLD, (
        f"Recall@5={report.recall_at_k:.2%} < {DEFAULT_RAG_RECALL_THRESHOLD:.0%}; "
        f"misses={[r.question_id for r in report.results if not r.hit]}"
    )
    assert report.passed is True
