"""Run ShopFlow detection benchmarks and write reports."""

import argparse
import json
import subprocess
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Annotated

import yaml
from evals.metrics.detection import DetectionMetrics, aggregate
from evals.replay import ROOT, SCENARIOS_DIR, Replay, replay
from pydantic import BaseModel, ConfigDict, Field

from datapulse_simulator.faults.schema import load_scenarios

DEFAULT_SEEDS = (42, 43, 44)


class Thresholds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    detection_recall: Annotated[float, Field(gt=0, le=1)]
    false_positive_rate: Annotated[float, Field(gt=0, le=1)]
    mttd_ticks: Annotated[float, Field(ge=0, allow_inf_nan=False)]

    def evaluate(self, metrics: DetectionMetrics) -> dict[str, bool]:
        return {
            "detection_recall": metrics.recall >= self.detection_recall,
            "false_positive_rate": (
                metrics.false_positive_rate is not None
                and metrics.false_positive_rate < self.false_positive_rate
            ),
            "mttd_ticks": metrics.mttd_ticks is not None and metrics.mttd_ticks <= self.mttd_ticks,
        }


@dataclass(frozen=True, slots=True)
class Report:
    date: str
    sha: str
    dirty: bool
    metrics: DetectionMetrics
    thresholds: dict[str, float]
    checks: dict[str, bool]
    replays: list[Replay]

    @property
    def passed(self) -> bool:
        return all(self.checks.values())

    def write(self, directory: Path) -> tuple[Path, Path]:
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"{self.date}-{self.sha}"
        markdown = directory / f"{stem}.md"
        structured = directory / f"{stem}.json"
        payload = asdict(self) | {"evaluation": "detection", "passed": self.passed}
        markdown.write_text(self.markdown(), encoding="utf-8")
        structured.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return markdown, structured

    def markdown(self) -> str:
        metrics = self.metrics
        source = f"`{self.sha}`" + (" with local changes" if self.dirty else "")
        lines = [
            "# ShopFlow detection evaluation",
            "",
            f"Replay date {self.date}. Source commit {source}.",
            "",
            f"Thresholds {'passed' if self.passed else 'failed'}.",
            "",
            "| Metric | Observed | Threshold | Result |",
            "|---|---:|---:|---|",
            f"| Recall | {metrics.recall:.2%} ({metrics.detected_in_time}/{metrics.trials}) | "
            f"≥ {self.thresholds['detection_recall']:.0%} | {self._status('detection_recall')} |",
            f"| False-positive rate | {_display(metrics.false_positive_rate, '.2%')} "
            f"({metrics.false_positives}/{metrics.checks} checks) | "
            f"< {self.thresholds['false_positive_rate']:.0%} | "
            f"{self._status('false_positive_rate')} |",
            f"| Mean time to detect | {_display(metrics.mttd_ticks, '.2f')} ticks | "
            f"≤ {self.thresholds['mttd_ticks']:g} ticks | {self._status('mttd_ticks')} |",
            "",
            "Mean incidents per effective fault "
            f"{_display(metrics.mean_incidents_per_fault, '.2f')} (target 1.0 to 1.2).",
            "",
            f"Excluded {metrics.check_errors} checks with execution errors.",
            "",
            "## Replays",
            "",
            "| Seed | Ticks | Pipeline runs | Incidents | Timeline events |",
            "|---:|---:|---:|---:|---:|",
        ]
        for item in self.replays:
            lines.append(
                f"| {item.seed} | {item.ticks} | {item.pipeline_runs} | "
                f"{item.incidents} | {item.incident_events} |"
            )
        lines.extend(
            [
                "",
                "## Scenario results",
                "",
                "| Seed | Scenario | Fault tick | Signal tick | Delay | Limit | Signal | Result | "
                "Incidents |",
                "|---:|---|---:|---:|---:|---:|---|---|---:|",
            ]
        )
        for replayed in self.replays:
            for trial in replayed.detections.trials:
                detection = trial.detection
                evidence = (
                    f"`{detection.dataset}` {detection.source} `{detection.kind}`"
                    if detection
                    else "—"
                )
                outcome = "On time" if trial.detected_in_time else "Missed deadline"
                incident_count = len(trial.incidents)
                if trial.first_fault_tick is None:
                    outcome = "No effective injection"
                    incident_count = None
                lines.append(
                    f"| {trial.seed} | `{trial.scenario}` | {_display(trial.first_fault_tick)} | "
                    f"{_display(detection.tick if detection else None)} | "
                    f"{_display(trial.delay_ticks)} | "
                    f"{trial.deadline_ticks} | {evidence} | {outcome} | "
                    f"{_display(incident_count)} |"
                )
        return "\n".join(lines) + "\n"

    def _status(self, metric: str) -> str:
        return "Pass" if self.checks[metric] else "Fail"


def _display(value: float | None, spec: str = "g") -> str:
    return format(value, spec) if value is not None else "—"


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eval", choices=("detection",), default="detection")
    parser.add_argument("--seeds", type=int, nargs="+", default=DEFAULT_SEEDS)
    parser.add_argument("--scenario", action="append", default=[])
    parser.add_argument("--ticks", type=int, default=48)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--reports-dir", type=Path, default=ROOT / "evals" / "reports")
    args = parser.parse_args()

    seeds: tuple[int, ...] = tuple(args.seeds)
    if len(set(seeds)) != len(seeds) or any(seed < 0 or seed >= 2**63 for seed in seeds):
        parser.error("seeds must be distinct nonnegative 63-bit integers")
    if args.workers < 1:
        parser.error("--workers must be positive")
    catalog = load_scenarios(SCENARIOS_DIR)
    chosen: tuple[str, ...] = tuple(dict.fromkeys(args.scenario or sorted(catalog)))
    if unknown := set(chosen) - catalog.keys():
        parser.error("unknown scenarios: " + ", ".join(sorted(unknown)))
    scenarios = [catalog[name] for name in chosen]
    last_required_tick = max(
        max(
            scenario.end_tick or scenario.start_tick,
            scenario.start_tick + scenario.expected.max_ticks_to_detect,
        )
        for scenario in scenarios
    )
    if args.ticks <= last_required_tick:
        parser.error(
            f"--ticks must be at least {last_required_tick + 1} for the selected scenarios"
        )

    thresholds = Thresholds.model_validate(
        yaml.safe_load((ROOT / "evals" / "thresholds.yaml").read_text(encoding="utf-8"))
    )
    sha, dirty = _git("rev-parse", "--short", "HEAD"), bool(_git("status", "--porcelain"))
    print(f"Evaluating {len(scenarios)} scenarios across {len(seeds)} seeds", flush=True)
    with ProcessPoolExecutor(max_workers=min(args.workers, len(seeds))) as pool:
        futures = [pool.submit(replay, seed, scenarios, args.ticks) for seed in seeds]
        results = [future.result() for future in futures]

    metrics = aggregate([result.detections for result in results])
    report = Report(
        date.today().isoformat(),
        sha,
        dirty,
        metrics,
        thresholds.model_dump(),
        thresholds.evaluate(metrics),
        results,
    )
    for path in report.write(args.reports_dir):
        print(path)
    print(
        f"Recall {metrics.recall:.2%}, "
        f"false-positive rate {_display(metrics.false_positive_rate, '.2%')}, "
        f"MTTD {_display(metrics.mttd_ticks, '.2f')} ticks, "
        f"mean incidents per fault {_display(metrics.mean_incidents_per_fault, '.2f')}"
    )
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
