# ShopFlow orders contract

`OrderContract` validates PostgreSQL `shopflow_src.orders` as it enters `raw.orders`. Each row represents a single-item order.

| Fields | Expected values |
|---|---|
| `order_id`, `customer_id`, `product_id` | Required non-negative integer identifiers |
| `quantity` | Positive integer |
| `amount` | Required finite, non-negative decimal in the reported currency |
| `currency` | Three uppercase letters representing the source ISO 4217 currency code |
| `country` | ShopFlow market code `US`, `MX`, `BR`, `GB`, `DE` or `ES` |
| `channel` | `web`, `mobile_app` or `marketplace` |
| `status` | `placed` or `cancelled` |
| `created_at`, `updated_at` | Required timestamps with a time zone |

A missing `customer_id` or `amount` produces a failed contract check. The default `warn` policy retains the row with its original values for downstream detection. To quarantine violations, use `contract_policy=quarantine` in the settings of `raw.orders` in the dataset catalog. Rejected records and their errors appear in `raw.orders_quarantine`.
