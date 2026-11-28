# ADR-0001: DuckDB as the demo warehouse, behind a `Warehouse` interface

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

DataPulse AI needs an analytical warehouse with `raw`, `staging` and `marts` layers to profile data, run quality checks and let agents query data. The whole demo must run on a laptop with a single command and no cloud account. At the same time, the platform should be credible for teams that run Postgres, BigQuery or Snowflake, and a later cloud deployment must not require rewriting domain logic.

## Decision

We will use **DuckDB** as the warehouse for local development, tests and the demo. All warehouse access goes through a `Warehouse` protocol in `datapulse_core` (query with row limit and timeout, partition cloning into a sandbox schema, schema introspection). Domain packages depend only on the protocol; the DuckDB adapter is one implementation among future ones.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Postgres as the warehouse | Already used for metadata, but it is a row store; analytical profiling is slower and mixing metadata with warehouse data blurs privilege boundaries. |
| BigQuery or Snowflake | Requires a cloud account, credentials and spend; breaks the "runs offline in minutes" goal. |
| Direct DuckDB calls without an interface | Simplest today, but couples every package to DuckDB and makes a second backend a rewrite. |

## Consequences

- **Positive:** zero infrastructure, fast startup, a file-based warehouse that is easy to reset; dbt has a mature DuckDB adapter.
- **Positive:** the interface makes the backend swappable and lets tests use an in-memory instance.
- **Negative:** DuckDB allows a single writer process, so ingestion, dbt runs and the executor must coordinate writes.
- **Negative:** SQL dialect differences must be handled (sqlglot transpilation) before another backend is added.
