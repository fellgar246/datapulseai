"""Integration tests indexing the full initial ShopFlow corpus into PostgreSQL + pgvector."""

from collections.abc import Iterator
from pathlib import Path

import pytest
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


def test_initial_corpus_indexes_runbooks_contracts_and_dbt_docs_and_is_searchable(
    api_engine: Engine, agent_engine: Engine
) -> None:
    embedder = LocalEmbeddingProvider()
    indexer = DocumentIndexer(embedder)

    with Session(api_engine) as session:
        session.execute(delete(Document))
        first = index_initial_corpus(
            session,
            indexer,
            knowledge_dir=ROOT / "knowledge",
            dbt_project_dir=ROOT / "pipelines" / "dbt_shopflow",
        )
        session.commit()

        # 7 runbooks + 4 contracts + 11 dbt docs (7 models + 4 raw sources) = 22 documents.
        assert len(first) == 22
        assert all(r.status == "created" for r in first)
        assert all(r.chunk_count >= 1 for r in first)

        # Re-indexing the entire corpus with no changes is a complete no-op.
        second = index_initial_corpus(
            session,
            indexer,
            knowledge_dir=ROOT / "knowledge",
            dbt_project_dir=ROOT / "pipelines" / "dbt_shopflow",
        )
        session.commit()
        assert len(second) == 22
        assert all(r.status == "unchanged" for r in second)

    searcher = HybridSearch(embedder)
    with Session(agent_engine) as session:
        dbt_hits = searcher.search(
            session, "daily_revenue_grain_is_unique", limit=3, doc_types=["dbt_doc"]
        )
        assert dbt_hits
        assert dbt_hits[0].dataset_node_id == "marts.daily_revenue"

        rb_hits = searcher.search(
            session, "amount_cents schema rename", limit=3, doc_types=["runbook"]
        )
        assert rb_hits
        assert rb_hits[0].source_path == "knowledge/runbooks/schema_change.md"

        contract_hits = searcher.search(
            session, "orders_quarantine contract_policy", limit=3, doc_types=["contract"]
        )
        assert contract_hits
        assert contract_hits[0].source_path == "knowledge/contracts/orders.md"
