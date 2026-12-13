"""Read-only `search_knowledge` agent tool and citation existence check."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_agents.tools.models import ToolInput
from datapulse_core.db.tables import DocChunk
from datapulse_core.models import Citation
from datapulse_rag.chunker import DocType
from datapulse_rag.search import HybridSearch

__all__ = [
    "KnowledgeHitOutput",
    "SearchKnowledgeInput",
    "SearchKnowledgeOutput",
    "citation_exists",
    "search_knowledge",
]


class SearchKnowledgeInput(ToolInput):
    """Input for hybrid search over runbooks, data contracts, dbt docs, and postmortems."""

    query: Annotated[str, Field(min_length=1, max_length=500)]
    limit: Annotated[int, Field(ge=1, le=10)] = 5
    doc_types: tuple[DocType, ...] = ()
    dataset_node_id: str | None = None


class KnowledgeHitOutput(BaseModel):
    """One knowledge chunk returned to the agent with citation identifiers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID
    chunk_id: UUID
    title: str
    doc_type: str
    source_path: str
    heading_path: tuple[str, ...]
    content: str
    dataset_node_id: str | None
    rrf_score: float


class SearchKnowledgeOutput(BaseModel):
    """Ranked hybrid search results from the knowledge base."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hits: tuple[KnowledgeHitOutput, ...]


def search_knowledge(
    session: Session,
    searcher: HybridSearch,
    request: SearchKnowledgeInput,
) -> SearchKnowledgeOutput:
    """Execute hybrid knowledge search and return citation-ready hits."""
    hits = searcher.search(
        session,
        request.query,
        limit=request.limit,
        doc_types=request.doc_types or None,
        dataset_node_id=request.dataset_node_id,
    )
    return SearchKnowledgeOutput(
        hits=tuple(
            KnowledgeHitOutput(
                document_id=hit.document_id,
                chunk_id=hit.chunk_id,
                title=hit.title,
                doc_type=hit.doc_type,
                source_path=hit.source_path,
                heading_path=hit.heading_path,
                content=hit.content,
                dataset_node_id=hit.dataset_node_id,
                rrf_score=round(hit.rrf_score, 6),
            )
            for hit in hits
        )
    )


def citation_exists(session: Session, citation: Citation) -> bool:
    """Return True iff `(document_id, chunk_id)` points to an existing `doc_chunks` row."""
    found = session.scalar(
        select(DocChunk.id).where(
            DocChunk.id == citation.chunk_id,
            DocChunk.document_id == citation.document_id,
        )
    )
    return found is not None
