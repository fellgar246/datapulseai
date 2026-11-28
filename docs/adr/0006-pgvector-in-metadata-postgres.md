# ADR-0006: pgvector in the same Postgres as the metadata store

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

The knowledge service indexes runbooks, dataset descriptions, data contracts and generated postmortems, and serves hybrid search (keyword + vector) with citations to the agents. The platform already runs Postgres 16 for its metadata store (incidents, profiles, check results, lineage, audit log). The local stack should stay small.

## Decision

We will store embeddings with **pgvector** in the same Postgres instance as the metadata. Hybrid retrieval combines Postgres full-text search and vector similarity in SQL, fused with Reciprocal Rank Fusion. Access goes through an `EmbeddingProvider` interface for embeddings and a repository layer for search.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Qdrant | Excellent vector engine, but one more service to run, back up and secure. |
| Weaviate | Same operational cost, plus its own query language. |
| In-memory index (FAISS) | No persistence or filtering by metadata without extra work. |

## Consequences

- **Positive:** one database to operate; documents can be joined with incidents and datasets in a single query.
- **Positive:** transactional consistency between documents, chunks and metadata.
- **Negative:** at large scale a dedicated vector store would perform better; acceptable for the expected corpus size.
- **Negative:** vector index tuning shares resources with metadata workloads.
