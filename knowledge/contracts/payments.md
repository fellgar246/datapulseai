# ShopFlow payments contract

`PaymentContract` validates the payments REST API response rows as they enter `raw.payments`. Each row represents a payment attempt.

| Fields | Expected values |
|---|---|
| `payment_id` | Required nonempty provider identifier |
| `order_id` | Required non-negative integer order identifier |
| `amount` | Required finite, non-negative decimal in the payment currency. Decimal strings are valid. |
| `currency` | Three uppercase letters representing the source ISO 4217 currency code |
| `method` | `card`, `paypal`, `bank_transfer` or `gift_card` |
| `status` | `captured` or `failed` |
| `created_at`, `updated_at` | Required timestamps with a time zone |

The default `warn` policy records violations and preserves source values. With `contract_policy=quarantine` in the settings of `raw.payments`, rejected rows and their errors are stored in `raw.payments_quarantine`.
