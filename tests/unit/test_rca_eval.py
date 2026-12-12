"""Unit tests for RCA evaluation metrics and faithfulness judges (T-F4-13)."""

from contextlib import contextmanager
from typing import Any, cast

import evals.agent_benchmarks as agent_benchmarks
import pytest
from evals.judges.faithfulness import LLMFaithfulnessJudge, score_faithfulness
from evals.metrics.rca import (
    RcaGroundTruth,
    RcaThresholds,
    RcaTrial,
    evaluate_rca_trials,
    percentile,
)
from evals.replay import SCENARIOS_DIR

from datapulse_core.interfaces import LLMRequest, LLMResponse, LLMUsage, ToolCall
from datapulse_core.models import EvidenceItem, RootCauseHypothesis
from datapulse_core.settings import Settings
from datapulse_simulator.faults.schema import load_scenarios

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


def test_evaluate_rca_trials_rejects_duplicate_agent_run_id_across_cases() -> None:
    gt_a = RcaGroundTruth(
        scenario_id="schema_drift_amount",
        root_node="source.orders",
        category="schema_change",
    )
    gt_b = RcaGroundTruth(
        scenario_id="null_customer_fk",
        root_node="source.orders",
        category="upstream_bug",
    )
    shared_run = "00000000-0000-0000-0000-000000000001"
    with pytest.raises(ValueError, match="duplicate agent_run_id"):
        evaluate_rca_trials(
            [
                RcaTrial(
                    scenario_id="schema_drift_amount",
                    seed=42,
                    ground_truth=gt_a,
                    hypothesis=_hypothesis("source.orders", "schema_change"),
                    cost_usd=0.05,
                    latency_s=10.0,
                    incident_id="inc-1",
                    agent_run_id=shared_run,
                ),
                RcaTrial(
                    scenario_id="null_customer_fk",
                    seed=42,
                    ground_truth=gt_b,
                    hypothesis=_hypothesis("source.orders", "upstream_bug"),
                    cost_usd=0.05,
                    latency_s=10.0,
                    incident_id="inc-1",
                    agent_run_id=shared_run,
                ),
            ]
        )


def test_rca_benchmark_isolates_same_dataset_faults_on_same_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = load_scenarios(SCENARIOS_DIR)
    s1 = catalog["schema_drift_amount"]
    s2 = catalog["null_customer_fk"]
    assert s1.ground_truth.root_node == s2.ground_truth.root_node == "source.orders"

    replayed: list[tuple[int, tuple[str, ...], int]] = []

    @contextmanager
    def fake_replay_workspace(
        seed: int, scenarios: Any, ticks: int, *, cache_dir: Any = None
    ) -> Any:
        ids = tuple(sc.id for sc in scenarios)
        replayed.append((seed, ids, ticks))
        assert cache_dir is None
        yield object()

    def fake_score_rca_case(
        _workspace: Any, scenario: Any, _settings: Any, _provider: Any
    ) -> RcaTrial:
        idx = len(replayed)
        gt = RcaGroundTruth(
            scenario_id=scenario.id,
            root_node=scenario.ground_truth.root_node,
            category=scenario.ground_truth.category,
        )
        return RcaTrial(
            scenario_id=scenario.id,
            seed=42,
            ground_truth=gt,
            hypothesis=_hypothesis(gt.root_node, gt.category),
            cost_usd=0.04,
            latency_s=8.0,
            incident_id=f"incident-{idx}",
            agent_run_id=f"run-{idx}",
        )

    monkeypatch.setattr(agent_benchmarks, "build_llm_provider", lambda _s: object())
    monkeypatch.setattr(agent_benchmarks, "replay_workspace", fake_replay_workspace)
    monkeypatch.setattr(agent_benchmarks, "score_rca_case", fake_score_rca_case)

    settings = cast(Settings, object())
    first = agent_benchmarks.benchmark_rca_case(42, s1, 48, settings)
    second = agent_benchmarks.benchmark_rca_case(42, s2, 48, settings)

    # Each fault got its own isolated single-fault replay on the same seed, capped at needed ticks.
    assert replayed == [
        (42, ("schema_drift_amount",), agent_benchmarks.scenario_ticks(s1, 48)),
        (42, ("null_customer_fk",), agent_benchmarks.scenario_ticks(s2, 48)),
    ]
    assert agent_benchmarks.scenario_ticks(catalog["currency_mxn_shift"], 48) == 18
    assert agent_benchmarks.scenario_ticks(s1, 48) == 33
    assert agent_benchmarks.scenario_ticks(s2, 48) == 31
    assert first.incident_id != second.incident_id
    assert first.agent_run_id != second.agent_run_id

    report = evaluate_rca_trials([first, second])
    assert report.trials == 2
    assert report.top1_accuracy == 1.0
    assert {r.incident_id for r in report.results} == {"incident-1", "incident-2"}
    assert {r.agent_run_id for r in report.results} == {"run-1", "run-2"}
