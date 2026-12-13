# Schema Change Runbook

Category: `schema_change`

## Symptoms

- Sudden 100% NULL rate or missing-column failures on a previously populated column in `raw.*` and downstream `staging.*` or `marts.*` models.
- `schema_diffs` entries recorded in `get_recent_changes` showing renamed, dropped, or retyped columns (for example, `amount` renamed to `amount_cents`).
- Downstream `not_null` checks and revenue or LTV aggregations failing simultaneously across dependent models.

## Diagnosis

1. Run `get_recent_changes` on the affected `raw.*` dataset to inspect `schema_diffs` and confirm the exact column rename, drop, or type change.
2. Trace downstream impact with `get_lineage(node_id, direction="both", depth=3)` to verify how `raw.*` propagates into `staging.*` and `marts.*`.
3. Confirm with `run_sql_readonly` that NULL values begin at a sharp timestamp boundary in `raw.*` while earlier historical rows remain populated.
4. Distinguish origin from warehouse manifestation: when the column changed in the external feed before ingestion, the root cause node is `source.<entity>` (with `raw.<entity>` as first manifestation).

## Remediation

- Coordinate with the upstream producer to revert an unintended breaking schema change, or update the staging SQL model to coalesce/map the new column (e.g., converting cents to base currency units).
- Re-run dbt staging and mart models and backfill affected partitions once the mapping is deployed.

## Prevention

- Enforce pre-ingestion schema contract checks against expected column names and types.
- Require versioned producer contracts and deprecation windows before renaming or dropping columns.
