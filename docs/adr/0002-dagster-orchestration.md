# ADR-0002: Dagster for orchestration instead of Airflow

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

Ingestion and transformation must run as scheduled pipelines whose every run is recorded, so that profiling and quality checks can be attached to each materialization. The platform relies heavily on lineage and run metadata to group alerts and investigate incidents, and dbt models must be part of the same graph.

## Decision

We will use **Dagster** with software-defined assets for ingestion and dbt models. Each asset materialization emits run metadata and OpenLineage events, and triggers profiling and quality checks after it completes.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Apache Airflow | Task-centric rather than data-centric; lineage and asset metadata need extra plugins and a heavier local setup. |
| Prefect | Good developer experience, but its asset and lineage model is less mature for dbt-centric projects. |
| Cron + scripts | No run history, retries or lineage; we would rebuild an orchestrator badly. |

## Consequences

- **Positive:** assets map one-to-one to warehouse tables, which simplifies lineage and per-run metadata.
- **Positive:** first-class dbt integration and a local UI for debugging pipeline runs.
- **Negative:** Dagster is less common than Airflow in some teams; readers may need a short introduction.
- **Negative:** adds a daemon and a web server to the local stack.
