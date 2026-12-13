# Distribution Shift Runbook

Category: `distribution_shift`

## Symptoms

- `distribution` anomalies (`psi_ks` or quantile drift) fire on numeric or categorical columns without schema changes, NULL spikes, or join fanout.
- Mean, median, or category proportions shift sharply relative to the rolling baseline window.
- Downstream KPIs move unexpectedly despite stable row counts and passing uniqueness/freshness checks.

## Diagnosis

1. Inspect `get_anomalies` and `get_profile_history` to compare current quantiles, mean, and categorical shares against prior ticks.
2. Run `run_sql_readonly` to break down the affected metric by `country`, `currency`, `channel`, or `category` over time to locate where the shift concentrates.
3. Rule out `transform_logic` (compare `raw.*` vs `marts.*`), `schema_change`, and `upstream_bug` (such as unit/currency mismatch against reconciled tables) before classifying the incident as a pure `distribution_shift`.

## Remediation

- Confirm with business/product owners whether the shift reflects an expected promotion, pricing change, or seasonal traffic event.
- If unintended, trace the upstream feature or campaign change and update anomaly baselines once confirmed legitimate.

## Prevention

- Maintain documented expected value ranges and segment baselines in data contracts.
- Pair distribution monitors with reconciliation checks so data corruption is separated from legitimate business shifts.
