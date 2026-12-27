# Architecture decision records

Each significant architecture decision is recorded as a short document: its context, the decision, the alternatives considered and its consequences. New records start from the [template](0000-template.md) and take the next free number. A decision is never edited after it is accepted; it is superseded by a new record.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-duckdb-demo-warehouse.md) | DuckDB as the demo warehouse, behind a `Warehouse` interface | Accepted |
| [0002](0002-dagster-orchestration.md) | Dagster for orchestration instead of Airflow | Accepted |
| [0003](0003-in-house-rules-engine.md) | In-house data quality rules engine that imports dbt tests | Accepted |
| [0004](0004-langgraph-agent-orchestration.md) | LangGraph to orchestrate agents | Accepted |
| [0005](0005-read-only-agents.md) | Agents are strictly read-only; only the executor writes | Accepted |
| [0006](0006-pgvector-in-metadata-postgres.md) | pgvector in the same Postgres as the metadata store | Accepted |
| [0007](0007-simulator-ground-truth-evaluation.md) | A simulator with ground truth as the source of truth for evaluation | Accepted |
| [0008](0008-llm-cassettes-in-ci.md) | LLM cassettes in CI, full evaluation nightly | Superseded by [0009](0009-manual-live-evaluation.md) |
| [0009](0009-manual-live-evaluation.md) | LLM cassettes in CI, full evaluation on demand | Accepted |
