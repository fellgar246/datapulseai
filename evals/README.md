# Evaluation scenarios

`scenarios/` holds the fault scenarios the simulator can inject, one YAML file per scenario named after its `id`. Each file says which source breaks, when, how (`mutation`), the real root cause (`ground_truth`) and what the platform must achieve (`expected`). The schema and the available mutations are described in the [simulator README](../packages/simulator/README.md#faults).

| Scenario | Fault | Root cause |
|---|---|---|
| `schema_drift_amount` | `orders.amount` is renamed to `amount_cents` and reported in cents | Schema change in the source |
| `duplicate_batch_retry` | A retry re-sends the previous hour of orders | Ingestion that is not idempotent |
| `late_payments` | Six hours of payments arrive six hours late | Late upstream job |
| `null_customer_fk` | 30 % of orders lose `customer_id` | Extractor bug |
| `currency_mxn_shift` | Mexican order amounts are multiplied by 17.35 and keep the USD label | Incorrect upstream currency unit |
| `missing_country_partition` | Brazilian orders and their associated payments are absent during the window | Missing country partition in the source |
| `revenue_join_fanout` | The revenue model joins orders and captured payments on UTC date | dbt join regression committed on an isolated Git branch |

## Detection benchmark

Run `make eval EVAL=detection` from the repository root with Docker running and the workspace dependencies available. The evaluator runs the seven scenarios at their configured ticks for each of seeds 42, 43 and 44. Each seed gets a new PostgreSQL container on a loopback port, a separate DuckDB warehouse and its own simulator state. It runs the ShopFlow Dagster job after every simulator tick, including dbt, profiling, checks, anomaly detection and incident creation.

The run writes Markdown and JSON under `evals/reports/<date>-<sha>` using the current commit and indicates whether the working tree has local changes. Both reports are generated locally. A threshold failure still writes both reports and exits with status 1.

- **Recall** is the share of scenario and seed pairs with an on-time failed check or newly recorded anomaly. The signal must match a listed kind and an affected dataset from `sim.fault_log`. The clock starts at the first tick with changed rows or an applied dbt patch. A scheduled mutation that has no effect counts as a miss.
- **False-positive rate** is the share of passed and failed check evaluations that are failed checks without a matching fault window. A fault window runs from the first effective tick through the last effective tick plus the scenario's detection budget. A failed rule attributed to a fault remains attributed until it passes again, since affected records can persist after injection ends. The report lists execution errors separately.
- **Mean time to detect** is the mean number of ticks from the first effective mutation to the first matching signal, including signals that miss the deadline within that fault window. Trials without a matching signal contribute to recall.
- **Mean incidents per effective fault** averages the number of distinct incident IDs linked to matching signals in each effective scenario and seed pair. A fault with no attributed incident contributes zero. The JSON report includes each attributed incident's candidate root and the datasets with matching signals. The target range is 1.0 to 1.2.

Use `EVAL_ARGS` to select scenarios, change the seed list or reduce parallelism for a focused replay. Give focused runs their own report directory to keep the full benchmark report.

```bash
make eval EVAL=detection EVAL_ARGS='--scenario late_payments --seeds 42 --workers 1 --reports-dir data/eval-smoke'
```
