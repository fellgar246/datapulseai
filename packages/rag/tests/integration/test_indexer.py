"""Integration tests for DocumentIndexer against real PostgreSQL + pgvector."""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

from datapulse_core.db.tables import EMBEDDING_DIM, DocChunk, Document
from datapulse_core.testing.postgres import Database
from datapulse_rag.embeddings import HashEmbeddingProvider
from datapulse_rag.indexer import DocumentIndexer, DocumentInput

pytestmark = pytest.mark.integration


@pytest.fixture
def api_engine(migrated: Database) -> Iterator[Engine]:
    engine = migrated.engine_for("datapulse_api")
    try:
        yield engine
    finally:
        engine.dispose()


class _CountingEmbedder:
    """Wrap HashEmbeddingProvider to assert embed() is skipped for unchanged documents."""

    def __init__(self) -> None:
        self._inner = HashEmbeddingProvider()
        self.dim = self._inner.dim
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        return self._inner.embed(texts)


def test_indexer_persists_chunks_with_pgvector_and_skips_unchanged_reindexes(
    api_engine: Engine,
) -> None:
    embedder = _CountingEmbedder()
    indexer = DocumentIndexer(embedder)
    published = datetime(2026, 2, 1, 9, 30, tzinfo=UTC)
    markdown = """# Schema Change Runbook

## Symptoms

Amount column turns 100% NULL after upstream rename to `amount_cents`.

## Remediation

Map `amount_cents / 100.0` in `staging.stg_orders`.
"""
    doc = DocumentInput(
        source_path="knowledge/runbooks/schema_change.md",
        content=markdown,
        doc_type="runbook",
        dataset_node_id="raw.orders",
        published_at=published,
    )

    with Session(api_engine) as session:
        session.execute(delete(Document))
        first = indexer.index_document(session, doc)
        session.commit()

        assert first.status == "created"
        assert first.chunk_count == 3
        assert embedder.calls == 1

        chunks = indexer.list_document_chunks(session, first.document_id)
        assert len(chunks) == 3
        assert [c.heading_path for c in chunks] == [
            ("Schema Change Runbook",),
            ("Schema Change Runbook", "Symptoms"),
            ("Schema Change Runbook", "Remediation"),
        ]
        for chunk in chunks:
            assert chunk.document_id == first.document_id
            assert chunk.title == "Schema Change Runbook"
            assert chunk.doc_type == "runbook"
            assert chunk.published_at == published

        # Verify pgvector embeddings and persisted tsvector were stored in Postgres.
        raw_chunk = session.get_one(DocChunk, first.chunk_ids[1])
        assert raw_chunk.embedding is not None
        assert len(raw_chunk.embedding) == EMBEDDING_DIM
        ts_match = session.scalar(
            text(
                "SELECT count(*) FROM doc_chunks "
                "WHERE id = :cid AND search_vector @@ plainto_tsquery('english', 'amount_cents')"
            ),
            {"cid": raw_chunk.id},
        )
        assert ts_match == 1

        # Reindexing the exact same document must NOT call embed() or create new chunks.
        second = indexer.index_document(session, doc)
        session.commit()
        assert second.status == "unchanged"
        assert second.document_id == first.document_id
        assert second.chunk_ids == first.chunk_ids
        assert embedder.calls == 1

        # Updating content replaces chunks cleanly and updates content_hash.
        updated_doc = DocumentInput(
            source_path="knowledge/runbooks/schema_change.md",
            content=markdown + "\n## Prevention\n\nAdd contract schema check.\n",
            doc_type="runbook",
            dataset_node_id="raw.orders",
            published_at=published,
        )
        third = indexer.index_document(session, updated_doc)
        session.commit()
        assert third.status == "updated"
        assert third.document_id == first.document_id
        assert third.chunk_count == 4
        assert third.chunk_ids != first.chunk_ids
        assert embedder.calls == 2

        total_rows = session.scalar(
            select(func.count())
            .select_from(DocChunk)
            .where(DocChunk.document_id == first.document_id)
        )
        assert total_rows == 4


def test_indexer_indexes_markdown_directory_deterministically(
    api_engine: Engine, tmp_path: Path
) -> None:
    runbooks = tmp_path / "runbooks"
    runbooks.mkdir()
    (runbooks / "b_late.md").write_text("# Late Data\n\n## Check\n\nVerify max(created_at).\n")
    (runbooks / "a_dup.md").write_text("# Duplicate Ingestion\n\n## Check\n\nCheck batch keys.\n")

    embedder = _CountingEmbedder()
    indexer = DocumentIndexer(embedder)

    with Session(api_engine) as session:
        first_pass = indexer.index_directory(
            session, runbooks, doc_type="runbook", base_dir=tmp_path
        )
        session.commit()
        assert [r.source_path for r in first_pass] == [
            "runbooks/a_dup.md",
            "runbooks/b_late.md",
        ]
        assert [r.status for r in first_pass] == ["created", "created"]
        assert embedder.calls == 2

        second_pass = indexer.index_directory(
            session, runbooks, doc_type="runbook", base_dir=tmp_path
        )
        session.commit()
        assert [r.status for r in second_pass] == ["unchanged", "unchanged"]
        assert embedder.calls == 2

        doc_count = session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.source_path.in_(["runbooks/a_dup.md", "runbooks/b_late.md"]))
        )
        assert doc_count == 2
