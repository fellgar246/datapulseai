"""Knowledge indexing, embeddings, and Markdown chunking for DataPulse RAG."""

from datapulse_rag.chunker import DocType, DocumentChunk, chunk_markdown, content_sha256
from datapulse_rag.embeddings import (
    DEFAULT_LOCAL_MODEL,
    HashEmbeddingProvider,
    LocalEmbeddingProvider,
    build_embedding_provider,
)
from datapulse_rag.indexer import (
    DocumentIndexer,
    DocumentInput,
    IndexedChunk,
    IndexResult,
)
from datapulse_rag.postmortem import (
    PostmortemResult,
    generate_and_index_postmortem,
    render_postmortem_markdown,
)
from datapulse_rag.search import HYBRID_SEARCH_SQL, HybridSearch, SearchHit
from datapulse_rag.sources import index_dbt_docs, index_initial_corpus, load_dbt_doc_inputs

__all__ = [
    "DEFAULT_LOCAL_MODEL",
    "HYBRID_SEARCH_SQL",
    "DocType",
    "DocumentChunk",
    "DocumentIndexer",
    "DocumentInput",
    "HashEmbeddingProvider",
    "HybridSearch",
    "IndexResult",
    "IndexedChunk",
    "LocalEmbeddingProvider",
    "PostmortemResult",
    "SearchHit",
    "build_embedding_provider",
    "chunk_markdown",
    "content_sha256",
    "generate_and_index_postmortem",
    "index_dbt_docs",
    "index_initial_corpus",
    "load_dbt_doc_inputs",
    "render_postmortem_markdown",
]
