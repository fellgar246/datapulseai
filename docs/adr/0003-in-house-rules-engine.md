# ADR-0003: In-house data quality rules engine that imports dbt tests

- **Status:** Accepted
- **Date:** 2026-11-27

## Context

Quality checks must run after every materialization, produce results in a format the incident manager and the agents understand (rule, dataset, observed value, threshold, severity), and support rules that dbt tests do not cover well, such as freshness, segmented row counts and cross-layer reconciliation. Teams that already have dbt tests should not have to rewrite them.

## Decision

We will build a **declarative rules engine**: rules live in YAML per dataset, are validated against a schema, and are compiled to SQL with **sqlglot** so the dialect can change with the warehouse. Supported types are `not_null`, `unique`, `accepted_values`, `range`, `regex`, `freshness`, `row_count`, `referential`, `reconciliation` and `custom_sql`. Existing dbt tests are imported from the dbt manifest and reported through the same result model.

## Alternatives considered

| Option | Why it was not chosen |
|---|---|
| Great Expectations | Heavy configuration and its own result format; hard to map cleanly to incidents and agent tools. |
| Soda Core | Good DSL, but less control over compilation, result storage and extension points. |
| dbt tests only | No freshness SLAs per run, limited result metadata, and checks would only run inside dbt. |

## Consequences

- **Positive:** full control over the result model, severities and how failures feed incidents and agents.
- **Positive:** compiled SQL is inspectable, which the console and the agents can show as evidence.
- **Negative:** we own the maintenance of rule types and their compilation.
- **Negative:** feature parity with mature tools is explicitly out of scope.
