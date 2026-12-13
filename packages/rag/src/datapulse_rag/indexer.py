"""Idempotent Markdown document indexer storing section chunks and pgvector embeddings."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import EMBEDDING_DIM, DocChunk, Document
from datapulse_core.interfaces import EmbeddingProvider
from datapulse_rag.chunker import DocType, chunk_markdown, content_sha256

__all__ = [
    "DocumentIndexer",
    "DocumentInput",
    "IndexResult",
    "IndexedChunk",
]


def _empty_details() -> dict[str, Any]:
    return {}


@dataclass(frozen=True, slots=True)
class DocumentInput:
    """A Markdown document to index into the knowledge base."""

    source_path: str
    content: str
    doc_type: DocType
    title: str | None = None
    dataset_node_id: str | None = None
    incident_id: UUID | None = None
    published_at: datetime | None = None
    details: Mapping[str, Any] = field(default_factory=_empty_details)


@dataclass(frozen=True, slots=True)
class IndexResult:
    """Outcome of indexing one document."""

    document_id: UUID
    source_path: str
    status: Literal["created", "updated", "unchanged"]
    chunk_count: int
    chunk_ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class IndexedChunk:
    """Persisted chunk joined with its parent document metadata."""

    chunk_id: UUID
    document_id: UUID
    position: int
    title: str
    heading_path: tuple[str, ...]
    doc_type: str
    published_at: datetime | None
    content: str
    content_hash: str


class DocumentIndexer:
    """Chunk Markdown documents by heading section and persist pgvector embeddings."""

    def __init__(
        self,
        embedder: EmbeddingProvider,
        *,
        max_chars: int = 1600,
        overlap_chars: int = 160,
    ) -> None:
        if embedder.dim != EMBEDDING_DIM:
            raise ValueError(
                f"embedder dimension {embedder.dim} does not match schema dimension {EMBEDDING_DIM}"
            )
        self._embedder = embedder
        self._max_chars = max_chars
        self._overlap_chars = overlap_chars

    def index_document(self, session: Session, doc: DocumentInput) -> IndexResult:
        """Index or update one Markdown document; skip unchanged documents by content hash."""
        normalized_path = doc.source_path.strip()
        if not normalized_path:
            raise ValueError("source_path must not be empty")

        doc_hash = content_sha256(doc.content)
        existing = session.scalar(select(Document).where(Document.source_path == normalized_path))
        published_at = (
            doc.published_at
            if doc.published_at is not None
            else (existing.published_at if existing is not None else datetime.now(UTC))
        )

        # Peek chunks only after checking whether the document is unchanged.
        if existing is not None and self._is_unchanged(existing, doc, doc_hash):
            existing_ids = tuple(
                session.scalars(
                    select(DocChunk.id)
                    .where(DocChunk.document_id == existing.id)
                    .order_by(DocChunk.position)
                ).all()
            )
            return IndexResult(
                document_id=existing.id,
                source_path=normalized_path,
                status="unchanged",
                chunk_count=len(existing_ids),
                chunk_ids=existing_ids,
            )

        chunks = chunk_markdown(
            doc.content,
            title=doc.title,
            doc_type=doc.doc_type,
            published_at=published_at,
            max_chars=self._max_chars,
            overlap_chars=self._overlap_chars,
        )
        resolved_title = doc.title or (chunks[0].title if chunks else Path(normalized_path).stem)

        status: Literal["created", "updated"]
        if existing is None:
            record = Document(
                source_path=normalized_path,
                title=resolved_title,
                doc_type=doc.doc_type,
                content_hash=doc_hash,
                dataset_node_id=doc.dataset_node_id,
                incident_id=doc.incident_id,
                published_at=published_at,
                details=dict(doc.details),
            )
            session.add(record)
            session.flush()
            status = "created"
        else:
            record = existing
            record.title = resolved_title
            record.doc_type = doc.doc_type
            record.content_hash = doc_hash
            record.dataset_node_id = doc.dataset_node_id
            record.incident_id = doc.incident_id
            record.published_at = published_at
            record.details = dict(doc.details)
            session.execute(delete(DocChunk).where(DocChunk.document_id == record.id))
            session.flush()
            status = "updated"

        embeddings = self._embedder.embed([c.content for c in chunks]) if chunks else []
        if len(embeddings) != len(chunks):
            raise RuntimeError(
                f"embedder returned {len(embeddings)} vectors for {len(chunks)} chunks"
            )

        persisted: list[DocChunk] = []
        for chunk, vector in zip(chunks, embeddings, strict=True):
            row = DocChunk(
                document_id=record.id,
                position=chunk.position,
                heading_path=list(chunk.heading_path),
                content=chunk.content,
                content_hash=chunk.content_hash,
                embedding=vector,
            )
            session.add(row)
            persisted.append(row)
        session.flush()

        return IndexResult(
            document_id=record.id,
            source_path=normalized_path,
            status=status,
            chunk_count=len(persisted),
            chunk_ids=tuple(row.id for row in persisted),
        )

    def index_directory(
        self,
        session: Session,
        directory: Path,
        *,
        doc_type: DocType,
        base_dir: Path | None = None,
    ) -> list[IndexResult]:
        """Recursively index all `*.md` files under `directory` in deterministic path order."""
        root = base_dir if base_dir is not None else directory
        results: list[IndexResult] = []
        for md_file in sorted(directory.rglob("*.md")):
            if not md_file.is_file():
                continue
            rel_path = md_file.relative_to(root).as_posix()
            mtime = datetime.fromtimestamp(md_file.stat().st_mtime, tz=UTC)
            results.append(
                self.index_document(
                    session,
                    DocumentInput(
                        source_path=rel_path,
                        content=md_file.read_text(encoding="utf-8"),
                        doc_type=doc_type,
                        published_at=mtime,
                    ),
                )
            )
        return results

    @staticmethod
    def list_document_chunks(session: Session, document_id: UUID) -> list[IndexedChunk]:
        """Return all persisted chunks for `document_id` with parent document metadata."""
        rows = session.execute(
            select(
                DocChunk.id,
                DocChunk.document_id,
                DocChunk.position,
                Document.title,
                DocChunk.heading_path,
                Document.doc_type,
                Document.published_at,
                DocChunk.content,
                DocChunk.content_hash,
            )
            .join(Document, Document.id == DocChunk.document_id)
            .where(DocChunk.document_id == document_id)
            .order_by(DocChunk.position)
        ).all()
        return [
            IndexedChunk(
                chunk_id=row.id,
                document_id=row.document_id,
                position=row.position,
                title=row.title,
                heading_path=tuple(row.heading_path),
                doc_type=row.doc_type,
                published_at=row.published_at,
                content=row.content,
                content_hash=row.content_hash,
            )
            for row in rows
        ]

    @staticmethod
    def _is_unchanged(existing: Document, doc: DocumentInput, doc_hash: str) -> bool:
        if existing.content_hash != doc_hash:
            return False
        if existing.doc_type != doc.doc_type:
            return False
        if existing.dataset_node_id != doc.dataset_node_id:
            return False
        if existing.incident_id != doc.incident_id:
            return False
        if doc.title is not None and existing.title != doc.title:
            return False
        return dict(existing.details) == dict(doc.details)
