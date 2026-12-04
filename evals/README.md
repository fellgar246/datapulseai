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
