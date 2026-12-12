"""RCA evaluation metrics for accuracy, faithfulness, mean cost, and p95 latency."""

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import mean

from evals.judges.faithfulness import FaithfulnessScore, score_faithfulness
from pydantic import BaseModel, ConfigDict, Field

from datapulse_core.models import RootCauseCategory, RootCauseHypothesis

__all__ = [
    "RcaEvalReport",
    "RcaGroundTruth",
    "RcaThresholds",
    "RcaTrial",
    "RcaTrialEvaluation",
    "ScenarioRcaSummary",
    "evaluate_rca_trials",
    "percentile",
]


class RcaGroundTruth(BaseModel):
    """Expected root cause for one ShopFlow fault scenario."""

    model_config = ConfigDict(frozen=True)

    scenario_id: str
    root_node: str
    category: RootCauseCategory


class RcaThresholds(BaseModel):
    """Minimum accuracy and maximum latency and cost for the benchmark."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    rca_top1: float = Field(default=0.70, gt=0.0, le=1.0)
    rca_top3: float = Field(default=0.85, gt=0.0, le=1.0)
    max_p95_latency_s: float = Field(default=120.0, gt=0.0)
    max_mean_cost_usd: float = Field(default=0.50, ge=0.0)


@dataclass(frozen=True, slots=True)
class RcaTrial:
    """One RCA run result paired with its scenario ground truth and runtime measurements."""

    scenario_id: str
    seed: int
    ground_truth: RcaGroundTruth
    hypothesis: RootCauseHypothesis | None
    cost_usd: float | None
    latency_s: float | None
    faithfulness: FaithfulnessScore | None = None
    error: str | None = None
    incident_id: str | None = None
    agent_run_id: str | None = None


@dataclass(frozen=True, slots=True)
class RcaTrialEvaluation:
    """Per-trial scored outcome."""

    scenario_id: str
    seed: int
    top1_hit: bool
    top3_hit: bool
    faithfulness: float
    cost_usd: float | None
    latency_s: float | None
    predicted_root: str | None
    predicted_category: str | None
    error: str | None
    incident_id: str | None = None
    agent_run_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScenarioRcaSummary:
    """Aggregated RCA metrics for one scenario across seeds."""

    scenario_id: str
    trials: int
    top1_accuracy: float
    top3_accuracy: float
    mean_faithfulness: float
    mean_cost_usd: float | None
    p95_latency_s: float | None


@dataclass(frozen=True, slots=True)
class RcaEvalReport:
    """Full RCA benchmark summary with per-scenario cost and p95 latency."""

    trials: int
    top1_accuracy: float
    top3_accuracy: float
    mean_faithfulness: float
    mean_cost_usd: float | None
    p95_latency_s: float | None
    by_scenario: dict[str, ScenarioRcaSummary]
    checks: dict[str, bool]
    passed: bool
    results: tuple[RcaTrialEvaluation, ...]

    def markdown(self) -> str:
        """Render a concise Markdown report including per-scenario cost and p95 latency."""
        lines = [
            "# RCA Evaluation Report",
            "",
            f"Status: {'PASSED' if self.passed else 'FAILED'} ({self.trials} trials)",
            "",
            "| Metric | Value | Check |",
            "|---|---:|---|",
            f"| Top-1 accuracy | {self.top1_accuracy:.2%} | {_flag(self.checks['rca_top1'])} |",
            f"| Top-3 accuracy | {self.top3_accuracy:.2%} | {_flag(self.checks['rca_top3'])} |",
            f"| Mean faithfulness | {self.mean_faithfulness:.2%} | — |",
            f"| Mean cost (USD) | {_display(self.mean_cost_usd, '.4f')} | "
            f"{_flag(self.checks['max_mean_cost_usd'])} |",
            f"| p95 latency (s) | {_display(self.p95_latency_s, '.2f')} | "
            f"{_flag(self.checks['max_p95_latency_s'])} |",
            "",
            "## By Scenario",
            "",
            "| Scenario | Trials | Top-1 | Top-3 | Faithfulness "
            "| Mean Cost (USD) | p95 Latency (s) |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for scenario_id in sorted(self.by_scenario):
            s = self.by_scenario[scenario_id]
            lines.append(
                f"| `{s.scenario_id}` | {s.trials} | {s.top1_accuracy:.2%} | "
                f"{s.top3_accuracy:.2%} | {s.mean_faithfulness:.2%} | "
                f"{_display(s.mean_cost_usd, '.4f')} | {_display(s.p95_latency_s, '.2f')} |"
            )
        return "\n".join(lines) + "\n"


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (`0 < pct <= 100`) over non-empty `values`."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil((pct / 100.0) * len(ordered)))
    return float(ordered[min(rank - 1, len(ordered) - 1)])


def evaluate_rca_trials(
    trials: Sequence[RcaTrial],
    *,
    thresholds: RcaThresholds | None = None,
) -> RcaEvalReport:
    """Evaluate RCA top-1, top-3, faithfulness, mean cost, and p95 latency per scenario."""
    limits = thresholds or RcaThresholds()
    scored: list[RcaTrialEvaluation] = []
    grouped: dict[str, list[RcaTrialEvaluation]] = defaultdict(list)
    seen_runs: set[str] = set()

    for trial in trials:
        if trial.agent_run_id is not None:
            if trial.agent_run_id in seen_runs:
                raise ValueError(f"duplicate agent_run_id across RCA cases: {trial.agent_run_id}")
            seen_runs.add(trial.agent_run_id)
        hyp = trial.hypothesis
        gt = trial.ground_truth
        top1 = hyp is not None and hyp.root_node == gt.root_node and hyp.category == gt.category
        top3 = top1 or (
            hyp is not None and hyp.category == gt.category and gt.root_node in hyp.alternatives[:2]
        )
        if trial.faithfulness is not None:
            faith = trial.faithfulness.score
        elif hyp is not None:
            faith = score_faithfulness(hyp).score
        else:
            faith = 0.0

        ev = RcaTrialEvaluation(
            scenario_id=trial.scenario_id,
            seed=trial.seed,
            top1_hit=top1,
            top3_hit=top3,
            faithfulness=faith,
            cost_usd=trial.cost_usd,
            latency_s=trial.latency_s,
            predicted_root=hyp.root_node if hyp is not None else None,
            predicted_category=hyp.category if hyp is not None else None,
            error=trial.error,
            incident_id=trial.incident_id,
            agent_run_id=trial.agent_run_id,
        )
        scored.append(ev)
        grouped[trial.scenario_id].append(ev)

    total = len(scored)
    top1_acc = sum(1 for item in scored if item.top1_hit) / total if total else 0.0
    top3_acc = sum(1 for item in scored if item.top3_hit) / total if total else 0.0
    mean_faith = sum(item.faithfulness for item in scored) / total if total else 0.0
    mean_cost = _mean_cost(scored)
    p95_lat = _p95_latency(scored)

    by_scenario: dict[str, ScenarioRcaSummary] = {}
    for scenario_id, items in sorted(grouped.items()):
        n = len(items)
        by_scenario[scenario_id] = ScenarioRcaSummary(
            scenario_id=scenario_id,
            trials=n,
            top1_accuracy=sum(1 for i in items if i.top1_hit) / n,
            top3_accuracy=sum(1 for i in items if i.top3_hit) / n,
            mean_faithfulness=sum(i.faithfulness for i in items) / n,
            mean_cost_usd=_mean_cost(items),
            p95_latency_s=_p95_latency(items),
        )

    checks = {
        "rca_top1": top1_acc >= limits.rca_top1,
        "rca_top3": top3_acc >= limits.rca_top3,
        "max_p95_latency_s": p95_lat is not None and p95_lat < limits.max_p95_latency_s,
        "max_mean_cost_usd": mean_cost is not None and mean_cost <= limits.max_mean_cost_usd,
    }
    return RcaEvalReport(
        trials=total,
        top1_accuracy=top1_acc,
        top3_accuracy=top3_acc,
        mean_faithfulness=mean_faith,
        mean_cost_usd=mean_cost,
        p95_latency_s=p95_lat,
        by_scenario=by_scenario,
        checks=checks,
        passed=all(checks.values()),
        results=tuple(scored),
    )


def _mean_cost(items: Sequence[RcaTrialEvaluation]) -> float | None:
    costs = [item.cost_usd for item in items if item.cost_usd is not None]
    return mean(costs) if costs else None


def _p95_latency(items: Sequence[RcaTrialEvaluation]) -> float | None:
    latencies = [item.latency_s for item in items if item.latency_s is not None]
    return percentile(latencies, 95.0) if latencies else None


def _display(value: float | None, spec: str) -> str:
    return format(value, spec) if value is not None else "—"


def _flag(ok: bool) -> str:
    return "PASS" if ok else "FAIL"
