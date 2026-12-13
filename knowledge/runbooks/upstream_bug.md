# Upstream Bug Runbook

Category: `upstream_bug`

## Symptoms

- Unexpected NULLs in required foreign keys or attributes (such as `customer_id IS NULL` in `raw.orders`) without a schema rename.
- Cross-table reconciliation failures where row counts and keys match, but a specific numeric or monetary column (for example, `orders.amount` vs `payments.amount`) shifts in unit, currency, or scale.
- An upstream producer silently drops a market or country slice, causing `MAX(created_at)` for one segment to stall while other segments continue arriving.

## Diagnosis

1. Inspect `get_anomalies` and `get_check_results` on `raw.*` and `staging.*` to identify the affected column, reconciliation rule, or segment.
2. Use `run_sql_readonly` to isolate the exact defect in `raw.*`:
   - For NULL spikes: count NULLs by time window on the flagged column (`WHERE <col> IS NULL`).
   - For unit/currency shifts: compare `raw.*` and `staging.*` values against reconciled tables (e.g., `orders.amount` vs captured `payments.amount` grouped by currency/country). If SQL isolates the shift to a single column while sibling columns and linked tables remain normal, attribute root cause to `source.<entity>.<column>`.
   - For dropped segments: group by segment/country with `COUNT(*)` and `MAX(created_at)` to confirm which slice stopped arriving from `source.<entity>`.
3. Rule out `schema_change`, `duplicate_ingestion`, and downstream `transform_logic` before concluding.

## Remediation

- Notify the upstream service owner with concrete affected IDs, timestamps, and value ratios.
- Quarantine or backfill affected records once the upstream bug is patched, then re-run downstream dbt models.

## Prevention

- Add source-level contract validations (foreign key non-null checks, cross-table amount reconciliation, and per-country volume monitors).
- Require canary rollouts for upstream pricing, currency, and checkout service releases.
