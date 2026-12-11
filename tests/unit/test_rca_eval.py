"""Unit tests for RCA evaluation metrics and faithfulness judges (T-F4-13)."""

import pytest
from evals.judges.faithfulness import LLMFaithfulnessJudge, score_faithfulness
from evals.metrics.rca import (
    RcaGroundTruth,
    RcaThresholds,
    RcaTrial,
    evaluate_rca_trials,
    percentile,
)

from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.models import EvidenceItem, RootCauseHypothesis

pytestmark = pytest.mark.unit


def _hypothesis(
    root_node: str,
    category: str = "schema_change",
    *,
    alternatives: list[str] | None = None,
    valid: bool = True,
) -> RootCauseHypothesis:
    return RootCauseHypothesis(
        root_node=root_node,
        category=category,  # type: ignore[arg-type]
        explanation=(
            f"Upstream {root_node} renamed amount to amount_cents, "
            "causing NULL amounts in raw.orders."
        ),
        evidence=[
            EvidenceItem(
                kind="query",
                summary=f"NULL amount rows in raw.orders traced to {root_node}",
                query="SELECT count(*) FROM raw.orders WHERE amount IS NULL",
                result_digest="abc",
                valid=valid,
            ),
            EvidenceItem(
                kind="lineage",
                summary=f"{root_node} feeds raw.orders and staging.stg_orders",
                valid=valid,
            ),
        ],
        confidence=0.9,
        alternatives=alternatives or [],
    )


def test_deterministic_faithfulness_rewards_verified_grounded_evidence() -> None:
    good = score_faithfulness(_hypothesis("source.orders", valid=True))
    assert good.judge == "deterministic"
    assert good.verified_ratio == 1.0
    assert good.grounded_root is True
    assert good.score >= 0.85
    assert good.unsupported_claims == ()

    bad = score_faithfulness(_hypothesis("source.orders", valid=False))
    assert bad.verified_ratio == 0.0
    assert bad.score < 0.3
    assert len(bad.unsupported_claims) >= 2


def test_llm_faithfulness_judge_parses_structured_tool_call() -> None:
    class StubProvider:
        def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(
                model=request.model,
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc_judge",
                        name="submit_faithfulness_judgment",
                        arguments={
                            "score": 0.92,
                            "grounded_root": True,
                            "unsupported_claims": [],
                        },
                    )
                ],
                usage=LLMUsage(input_tokens=50, output_tokens=20),
                cost_usd=0.0002,
            )

    judge = LLMFaithfulnessJudge(StubProvider(), "fixture-fast")
    scored = judge.evaluate(_hypothesis("source.orders"))
    assert scored.judge == "llm"
    assert scored.score == 0.92
    assert scored.grounded_root is True


def test_evaluate_rca_trials_computes_top1_top3_cost_and_p95_per_scenario() -> None:
    gt_drift = RcaGroundTruth(
        scenario_id="schema_drift_amount",
        root_node="source.orders",
        category="schema_change",
    )
    gt_late = RcaGroundTruth(
        scenario_id="late_payments",
        root_node="source.payments",
        category="late_data",
    )

    trials = [
        # Top-1 hit
        RcaTrial(
            scenario_id="schema_drift_amount",
            seed=42,
            ground_truth=gt_drift,
            hypothesis=_hypothesis("source.orders", "schema_change"),
            cost_usd=0.10,
            latency_s=12.0,
        ),
        # Top-1 hit
        RcaTrial(
            scenario_id="schema_drift_amount",
            seed=43,
            ground_truth=gt_drift,
            hypothesis=_hypothesis("source.orders", "schema_change"),
            cost_usd=0.20,
            latency_s=30.0,
        ),
        # Top-1 miss, Top-3 hit via alternatives
        RcaTrial(
            scenario_id="late_payments",
            seed=42,
            ground_truth=gt_late,
            hypothesis=_hypothesis("raw.payments", "late_data", alternatives=["source.payments"]),
            cost_usd=0.15,
            latency_s=25.0,
        ),
        # Top-1 hit
        RcaTrial(
            scenario_id="late_payments",
            seed=43,
            ground_truth=gt_late,
            hypothesis=_hypothesis("source.payments", "late_data"),
            cost_usd=0.05,
            latency_s=10.0,
        ),
    ]

    report = evaluate_rca_trials(trials, thresholds=RcaThresholds())

    assert report.trials == 4
    assert report.top1_accuracy == 0.75  # 3/4 >= 0.70
    assert report.top3_accuracy == 1.0  # 4/4 >= 0.85
    assert report.mean_cost_usd == pytest.approx(0.125)
    assert report.p95_latency_s == 30.0
    assert report.passed is True

    drift_summary = report.by_scenario["schema_drift_amount"]
    assert drift_summary.mean_cost_usd == pytest.approx(0.15)
    assert drift_summary.p95_latency_s == 30.0

    late_summary = report.by_scenario["late_payments"]
    assert late_summary.top1_accuracy == 0.5
    assert late_summary.top3_accuracy == 1.0
    assert late_summary.mean_cost_usd == pytest.approx(0.10)
    assert late_summary.p95_latency_s == 25.0

    md = report.markdown()
    assert "schema_drift_amount" in md
    assert "late_payments" in md
    assert "Mean Cost (USD)" in md
    assert "p95 Latency (s)" in md


def test_evaluate_rca_trials_fails_when_latency_or_cost_exceeds_nfr() -> None:
    gt = RcaGroundTruth(
        scenario_id="schema_drift_amount",
        root_node="source.orders",
        category="schema_change",
    )
    report = evaluate_rca_trials(
        [
            RcaTrial(
                scenario_id="schema_drift_amount",
                seed=42,
                ground_truth=gt,
                hypothesis=_hypothesis("source.orders", "schema_change"),
                cost_usd=0.75,
                latency_s=135.0,
            )
        ],
        thresholds=RcaThresholds(max_p95_latency_s=120.0, max_mean_cost_usd=0.50),
    )
    assert report.passed is False
    assert report.checks["max_p95_latency_s"] is False
    assert report.checks["max_mean_cost_usd"] is False
    assert percentile([10.0, 20.0, 30.0], 95.0) == 30.0
