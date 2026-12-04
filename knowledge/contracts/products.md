# ShopFlow products contract

`ProductContract` validates the product snapshots read from landing CSV files into `raw.products`. It parses the CSV text into the field types below for validation. Raw storage keeps the original CSV values for staging.

| Fields | Expected values |
|---|---|
| `product_id` | Required non-negative integer identifier |
| `sku`, `name` | Required nonempty text |
| `category` | `electronics`, `home`, `apparel`, `beauty`, `sports` or `books` |
| `price` | Finite, non-negative decimal in USD |
| `is_active` | Boolean, including CSV text `true` or `false` |
| `created_at`, `updated_at` | Required timestamps with a time zone |

The default `warn` policy records violations. With `contract_policy=quarantine` in the settings of `raw.products`, rejected rows and their errors are stored in `raw.products_quarantine`.
