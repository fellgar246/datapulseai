# ShopFlow customers contract

`CustomerContract` validates PostgreSQL `shopflow_src.customers` as it enters `raw.customers`. Each row represents a registered customer.

| Fields | Expected values |
|---|---|
| `customer_id` | Required non-negative integer identifier |
| `full_name`, `email`, `phone`, `city` | Required nonempty text. Phone and email follow the source representation. |
| `country` | ShopFlow market code `US`, `MX`, `BR`, `GB`, `DE` or `ES` |
| `created_at`, `updated_at` | Required timestamps with a time zone |

Customer names, email addresses and phone numbers are personal data. Contract check samples record the batch, row number and error codes. With `contract_policy=quarantine` in the settings of `raw.customers`, the original rejected records are stored in `raw.customers_quarantine`. The default policy is `warn`.
