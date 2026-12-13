# Transform Logic Runbook

Category: `transform_logic`

## Symptoms

- Distribution, volume, or grain-uniqueness anomalies fire on a downstream `staging.*` or `marts.*` model (such as `marts.daily_revenue`) while upstream `raw.*` and `staging.*` tables remain healthy.
- Aggregate totals (`SUM(revenue)`, `SUM(order_count)`) in a mart are multiplied by a large factor compared to the underlying `staging.*` source rows (join fanout).
- `get_recent_changes` on the affected dbt model shows a recent commit or deploy touching its SQL definition.

## Diagnosis

1. Call `get_recent_changes` on the alerting `marts.*` or `staging.*` model to check for recent dbt commits or deploys.
2. Run a concise `run_sql_readonly` reconciliation comparing aggregate counts and sums in the mart against its upstream `staging.*` inputs (for example, `SUM(order_count)` and `SUM(revenue)` in `marts.daily_revenue` vs `COUNT(*)` and `SUM(amount)` in `staging.stg_orders` for placed orders with captured payments).
3. Verify that `raw.*` has no schema drift, no missing segments, and no batch duplication; when upstream inputs are clean and the downstream model inflates or distorts metrics, set `root_node` to that downstream dbt model.

## Remediation

- Revert the faulty dbt commit or fix the join condition / deduplication CTE (for example, ensuring `SELECT DISTINCT order_id` before joining payments to orders).
- Run `dbt build` on the fixed model and its downstream dependents, then verify grain and reconciliation tests pass.

## Prevention

- Enforce grain uniqueness tests (`unique` on composite keys) and row-count/sum reconciliation tests in CI before merging dbt changes.
- Require pull request review for SQL join modifications in critical marts.
