"""Deterministic risk classification and approval quorum rules for remediation plans."""

from collections.abc import Sequence
from typing import Literal

from datapulse_core.models import RemediationAction, RiskLevel, Severity

__all__ = ["classify_risk", "requires_approvers_for"]

_LOW_RISK_ACTIONS: frozenset[RemediationAction] = frozenset({"notify_owner", "add_rule"})
_HIGH_IMPACT_ACTIONS: frozenset[RemediationAction] = frozenset(
    {"sql_patch", "backfill", "revert_commit"}
)


def classify_risk(
    action: RemediationAction,
    target_nodes: Sequence[str],
    *,
    incident_severity: Severity = "medium",
) -> RiskLevel:
    """Assign risk deterministically from the action, target blast radius, and severity."""
    if action in _LOW_RISK_ACTIONS:
        return "low"
    touches_critical_layer = any(node.startswith(("marts.", "raw.")) for node in target_nodes)
    if action in _HIGH_IMPACT_ACTIONS and (
        incident_severity == "critical" or len(target_nodes) >= 3 or touches_critical_layer
    ):
        return "high"
    return "medium"


def requires_approvers_for(risk: RiskLevel) -> Literal[1, 2]:
    """Return the mandatory approver count by rule (§7.2): 2 for `high`, 1 otherwise."""
    return 2 if risk == "high" else 1
