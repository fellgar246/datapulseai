"""Read-only diagnostics for configured reconciliation checks."""

from collections.abc import Sequence
from dataclasses import dataclass

from datapulse_agents.rca.state import RCAReconciliation

# Compare the checkout amount with its independently captured payment at the same
# order and currency, then check whether staging inherited the latest raw value.
_CAPTURED_ORDER_AMOUNTS_SQL = """\
WITH capture AS (
    SELECT order_id, currency, MAX(amount) AS amount
    FROM staging.stg_payments
    WHERE status = 'captured'
    GROUP BY order_id, currency
    HAVING COUNT(DISTINCT amount) = 1
), latest AS (
    SELECT order_id, amount, currency,
           ROW_NUMBER() OVER (
               PARTITION BY order_id ORDER BY updated_at DESC, _ingested_at DESC
           ) AS version_number
    FROM raw.orders
)
SELECT s.country, s.currency, COUNT(*) AS compared_orders,
       COUNT(*) FILTER (WHERE r.amount <> p.amount) AS raw_payment_mismatches,
       COUNT(*) FILTER (WHERE r.amount IS DISTINCT FROM s.amount) AS raw_staging_mismatches,
       ROUND(MIN(r.amount / NULLIF(p.amount, 0)) FILTER (WHERE r.amount <> p.amount), 2)
           AS min_mismatch_ratio,
       ROUND(MAX(r.amount / NULLIF(p.amount, 0)) FILTER (WHERE r.amount <> p.amount), 2)
           AS max_mismatch_ratio
FROM staging.stg_orders AS s
JOIN capture AS p ON p.order_id = s.order_id AND p.currency = s.currency
JOIN latest AS r ON r.order_id = s.order_id AND r.currency = s.currency AND r.version_number = 1
WHERE s.status = 'placed' AND s.amount IS NOT NULL
GROUP BY s.country, s.currency
ORDER BY raw_payment_mismatches DESC, s.country, s.currency"""


@dataclass(frozen=True, slots=True)
class ReconciliationDiagnostic:
    rule: RCAReconciliation
    query: str
    guidance: str


def reconciliation_diagnostic(
    checks: Sequence[RCAReconciliation],
) -> ReconciliationDiagnostic | None:
    """Locate a diagnostic for the supported business invariants."""
    for check in checks:
        match (check.dataset, check.rule_key):
            case ("staging.stg_orders", "captured_order_amounts_reconcile"):
                return ReconciliationDiagnostic(
                    check,
                    _CAPTURED_ORDER_AMOUNTS_SQL,
                    "Compare latest raw and staged order amounts with the independently "
                    "captured payment. If raw and staged values agree but their ratio to the "
                    "payment is consistently non-unit in a segment, the evidence isolates the "
                    "input amount column. Use the column-level source node in the conclusion.",
                )
            case ("marts.daily_revenue", "daily_revenue_order_count_reconciles"):
                left = check.left_sql.strip().removesuffix(";")
                right = check.right_sql.strip().removesuffix(";")
                return ReconciliationDiagnostic(
                    check,
                    f"SELECT (\n{left}\n) AS expected_order_count, "
                    f"(\n{right}\n) AS model_order_count",
                    "The expected count uses upstream orders with a captured payment. The model "
                    "count comes from the mart at the same business grain. An inflated model "
                    "count localizes fanout at that model when the lineage and revision history "
                    "support it. Inspect that mart rather than using unrelated upstream alerts.",
                )
            case _:
                continue
    return None
