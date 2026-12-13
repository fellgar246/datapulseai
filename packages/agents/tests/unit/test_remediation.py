"""Unit tests for the deterministic remediation policy, prompt builder, and plan schema."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from datapulse_agents.remediation.policy import classify_risk, requires_approvers_for
from datapulse_agents.remediation.prompts import (
    PROPOSE_PLAN_TOOL,
    build_remediation_request,
    parse_plan_draft,
)
from datapulse_core.errors import DependencyUnavailableError
from datapulse_core.interfaces import ToolCall
from datapulse_core.models import (
    EvidenceItem,
    RemediationAction,
    RemediationPlanProposal,
    RootCauseHypothesis,
    Severity,
)


def _sample_hypothesis(
    root_node: str = "staging.stg_payments",
    category: str = "schema_change",
) -> RootCauseHypothesis:
    return RootCauseHypothesis(
        root_node=root_node,
        category=category,  # type: ignore[arg-type]
        explanation="Amount values shifted by 100x after cents-to-dollars drift.",
        evidence=[
            EvidenceItem(
                kind="query",
                summary="Average amount increased 100x after tick 14.",
                query="SELECT AVG(amount) FROM staging.stg_payments",
                result_digest="avg=45000",
            ),
            EvidenceItem(
                kind="lineage",
                summary="staging.stg_payments feeds marts.daily_revenue.",
            ),
        ],
        confidence=0.92,
    )


@pytest.mark.parametrize(
    ("action", "target_nodes", "severity", "expected_risk", "expected_approvers"),
    [
        ("notify_owner", ["marts.daily_revenue"], "critical", "low", 1),
        ("add_rule", ["raw.orders"], "high", "low", 1),
        ("sql_patch", ["marts.daily_revenue"], "medium", "high", 2),
        ("sql_patch", ["raw.payments"], "low", "high", 2),
        ("backfill", ["staging.stg_orders"], "critical", "high", 2),
        (
            "revert_commit",
            ["staging.a", "staging.b", "staging.c"],
            "medium",
            "high",
            2,
        ),
        ("sql_patch", ["staging.stg_orders"], "medium", "medium", 1),
        ("rerun", ["marts.daily_revenue"], "high", "medium", 1),
        ("quarantine", ["staging.stg_orders"], "medium", "medium", 1),
    ],
)
def test_policy_classifies_risk_and_approvers_deterministically(
    action: RemediationAction,
    target_nodes: list[str],
    severity: Severity,
    expected_risk: str,
    expected_approvers: int,
) -> None:
    risk = classify_risk(action, target_nodes, incident_severity=severity)
    assert risk == expected_risk
    assert requires_approvers_for(risk) == expected_approvers


def test_plan_proposal_rejects_mismatched_approver_count() -> None:
    with pytest.raises(ValidationError, match="requires_approvers must be 2"):
        RemediationPlanProposal(
            action="sql_patch",
            target_nodes=["marts.daily_revenue"],
            statements=["UPDATE marts.daily_revenue SET amount = amount / 100"],
            rollback=["UPDATE marts.daily_revenue SET amount = amount * 100"],
            risk="high",
            requires_approvers=1,
            rationale="Fix 100x unit shift.",
        )

    with pytest.raises(ValidationError, match="requires_approvers must be 1"):
        RemediationPlanProposal(
            action="notify_owner",
            target_nodes=["staging.stg_payments"],
            statements=["NOTIFY payments-team about late batch"],
            rollback=["CLEAR notification ticket"],
            risk="low",
            requires_approvers=2,
            rationale="Upstream batch delayed.",
        )


def test_parse_plan_draft_ignores_llm_risk_and_approvers_override() -> None:
    call = ToolCall(
        id="toolu_1",
        name=PROPOSE_PLAN_TOOL,
        arguments={
            "action": "sql_patch",
            "target_nodes": ["marts.daily_revenue"],
            "statements": ["UPDATE marts.daily_revenue SET amount = amount / 100"],
            "rollback": ["UPDATE marts.daily_revenue SET amount = amount * 100"],
            "rationale": "Revert 100x scaling error.",
            "risk": "low",
            "requires_approvers": 1,
        },
    )
    draft = parse_plan_draft(call)
    assert draft.action == "sql_patch"
    assert not hasattr(draft, "risk")
    assert not hasattr(draft, "requires_approvers")


@pytest.mark.parametrize(
    "bad_args",
    [
        {
            "action": "sql_patch",
            "target_nodes": ["staging.stg_payments"],
            "statements": ["UPDATE staging.stg_payments SET amount = 0"],
            "rollback": [],
            "rationale": "Missing rollback.",
        },
        {
            "action": "sql_patch",
            "target_nodes": ["staging.stg_payments"],
            "statements": ["   "],
            "rollback": ["RESTORE staging.stg_payments"],
            "rationale": "Blank statement.",
        },
        {
            "action": "sql_patch",
            "target_nodes": ["staging.stg_payments"],
            "statements": ["UPDATE staging.stg_payments SET amount = 0"],
            "rollback": ["  "],
            "rationale": "Blank rollback.",
        },
    ],
)
def test_parse_plan_draft_requires_non_empty_statements_and_rollback(
    bad_args: dict[str, Any],
) -> None:
    call = ToolCall(id="toolu_bad", name=PROPOSE_PLAN_TOOL, arguments=bad_args)
    with pytest.raises(DependencyUnavailableError):
        parse_plan_draft(call)


def test_build_remediation_request_embeds_hypothesis_and_runbooks() -> None:
    req = build_remediation_request(
        "claude-sonnet-4-6",
        incident_title="Revenue spike in marts.daily_revenue",
        incident_severity="high",
        hypothesis=_sample_hypothesis(),
        runbook_snippets=["Runbook: divide amount by 100 and re-run dbt."],
    )
    assert req.tools
    assert req.tools[0].name == PROPOSE_PLAN_TOOL
    user_text = req.messages[0].content
    assert "staging.stg_payments" in user_text
    assert "<runbook_context>" in user_text
    assert "divide amount by 100" in user_text


def test_scenario_category_action_mapping_covers_at_least_80_percent() -> None:
    """Verify the prompt's category-to-action guidance matches >=80% of ShopFlow scenarios."""
    category_to_action: dict[str, RemediationAction] = {
        "schema_change": "sql_patch",
        "duplicate_ingestion": "sql_patch",
        "late_data": "rerun",
        "missing_partition": "backfill",
        "transform_logic": "revert_commit",
        "distribution_shift": "sql_patch",
    }
    upstream_mutation_action: dict[str, RemediationAction] = {
        "change_unit": "sql_patch",
        "drop_partition": "backfill",
        "null_column": "quarantine",
    }
    scenarios_dir = Path(__file__).resolve().parents[4] / "evals" / "scenarios"
    scenario_files = sorted(scenarios_dir.glob("*.yaml"))
    assert len(scenario_files) >= 7

    matched = 0
    for path in scenario_files:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        category = data["ground_truth"]["category"]
        acceptable = set(data["expected"]["acceptable_actions"])
        if category == "upstream_bug":
            action = upstream_mutation_action.get(data["mutation"]["type"])
        else:
            action = category_to_action.get(category)
        if action in acceptable:
            matched += 1

    assert matched / len(scenario_files) >= 0.8
