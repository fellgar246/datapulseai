"""Score the first detection of each injected scenario and count false positives."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from statistics import mean

from datapulse_simulator.faults.log import FaultRecord
from datapulse_simulator.faults.schema import Scenario


@dataclass(frozen=True, slots=True)
class Signal:
    tick: int
    dataset: str
    kind: str
    source: str
    incident_id: str | None = None
    candidate_root: str | None = None


@dataclass(frozen=True, slots=True)
class Check:
    tick: int
    dataset: str
    rule: str
    kind: str
    status: str
    incident_id: str | None = None
    candidate_root: str | None = None


@dataclass(frozen=True, slots=True)
class IncidentAttribution:
    incident_id: str
    candidate_root: str | None
    datasets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Trial:
    seed: int
    scenario: str
    first_fault_tick: int | None
    last_fault_tick: int | None
    deadline_ticks: int
    detection: Signal | None = None
    incidents: tuple[IncidentAttribution, ...] = ()
    delay_ticks: int | None = field(init=False)
    detected_in_time: bool = field(init=False)

    def __post_init__(self) -> None:
        delay = (
            self.detection.tick - self.first_fault_tick
            if self.first_fault_tick is not None and self.detection is not None
            else None
        )
        object.__setattr__(self, "delay_ticks", delay)
        object.__setattr__(
            self, "detected_in_time", delay is not None and delay <= self.deadline_ticks
        )


@dataclass(frozen=True, slots=True)
class SeedResult:
    trials: list[Trial]
    checks: int
    check_errors: int
    false_positives: list[Check]


@dataclass(frozen=True, slots=True)
class DetectionMetrics:
    trials: int
    detected_in_time: int
    recall: float
    checks: int
    check_errors: int
    false_positives: int
    false_positive_rate: float | None
    mttd_ticks: float | None
    mean_incidents_per_fault: float | None


def score_seed(
    seed: int,
    scenarios: Sequence[Scenario],
    fault_log: Sequence[FaultRecord],
    checks: Sequence[Check],
    anomalies: Sequence[Signal],
) -> SeedResult:
    effects: dict[str, list[FaultRecord]] = defaultdict(list)
    for record in fault_log:
        if record.seed == seed and (record.rows_affected > 0 or record.details.get("commit")):
            effects[record.scenario_id].append(record)

    ordered_checks = sorted(checks, key=lambda check: check.tick)
    signals = sorted(
        [
            *anomalies,
            *(
                Signal(c.tick, c.dataset, c.kind, "check", c.incident_id, c.candidate_root)
                for c in checks
                if c.status == "failed"
            ),
        ],
        key=lambda signal: (signal.tick, signal.dataset, signal.kind, signal.source),
    )
    trials: list[Trial] = []
    fault_windows: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for scenario in scenarios:
        records = sorted(effects[scenario.id], key=lambda record: record.tick)
        budget = scenario.expected.max_ticks_to_detect
        if not records:
            trials.append(Trial(seed, scenario.id, None, None, budget))
            continue
        first, last = records[0].tick, records[-1].tick
        datasets = {".".join(node.split(".")[:2]) for record in records for node in record.affected}
        for dataset in datasets:
            fault_windows[dataset].append((first, last + budget))
        matches = [
            signal
            for signal in signals
            if first <= signal.tick <= last + budget
            and signal.dataset in datasets
            and signal.kind in scenario.expected.detection_kinds
        ]
        by_incident: dict[str, tuple[str | None, set[str]]] = {}
        for signal in matches:
            if signal.incident_id is not None:
                _, names = by_incident.setdefault(
                    signal.incident_id, (signal.candidate_root, set())
                )
                names.add(signal.dataset)
        incidents = tuple(
            IncidentAttribution(incident_id, root, tuple(sorted(names)))
            for incident_id, (root, names) in sorted(by_incident.items())
        )
        trials.append(
            Trial(seed, scenario.id, first, last, budget, next(iter(matches), None), incidents)
        )

    false_positives: list[Check] = []
    attributable: set[tuple[str, str]] = set()
    for check in ordered_checks:
        rule = check.dataset, check.rule
        if check.status == "passed":
            attributable.discard(rule)
        if check.status == "failed" and rule not in attributable:
            if any(first <= check.tick <= last for first, last in fault_windows[check.dataset]):
                attributable.add(rule)
            else:
                false_positives.append(check)
    errors = sum(check.status == "error" for check in checks)
    return SeedResult(trials, len(checks) - errors, errors, false_positives)


def aggregate(results: Sequence[SeedResult]) -> DetectionMetrics:
    trials = [trial for result in results for trial in result.trials]
    on_time = sum(trial.detected_in_time for trial in trials)
    delays = [delay for trial in trials if (delay := trial.delay_ticks) is not None]
    incident_counts = [
        len(trial.incidents) for trial in trials if trial.first_fault_tick is not None
    ]
    checks = sum(result.checks for result in results)
    errors = sum(result.check_errors for result in results)
    false_positives = sum(len(result.false_positives) for result in results)
    return DetectionMetrics(
        len(trials),
        on_time,
        on_time / len(trials) if trials else 0.0,
        checks,
        errors,
        false_positives,
        false_positives / checks if checks else None,
        mean(delays) if delays else None,
        mean(incident_counts) if incident_counts else None,
    )
