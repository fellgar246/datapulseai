"""Detection scoring and the machine-readable evaluation report."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from evals.metrics.detection import Check, IncidentAttribution, Signal, aggregate, score_seed
from evals.replay import SCENARIOS_DIR, Replay
from evals.run_evals import Report, Thresholds

from datapulse_simulator.faults.log import FaultRecord
from datapulse_simulator.faults.schema import load_scenarios

pytestmark = pytest.mark.unit


def _fault(
    scenario: str,
    tick: int,
    affected: str,
    *,
    rows: int = 1,
    commit: str | None = None,
    seed: int = 42,
) -> FaultRecord:
    return FaultRecord(
        seed=seed,
        scenario_id=scenario,
        tick=tick,
        tick_start=datetime(2026, 1, 5, tzinfo=UTC),
        mutation="alter_model" if commit is not None else "change_unit",
        target=affected,
        root_node=affected,
        category="upstream_bug",
        affected=(affected,),
        rows_affected=rows,
        details={"commit": commit},
    )


def test_score_uses_effective_faults_and_compatible_signals() -> None:
    catalog = load_scenarios(SCENARIOS_DIR)
    currency, fanout, missing = (
        catalog["currency_mxn_shift"],
        catalog["revenue_join_fanout"],
        catalog["missing_country_partition"],
    )
    fault_log = [
        _fault(currency.id, 12, "raw.orders", rows=0),
        _fault(currency.id, 13, "raw.orders.amount"),
        _fault(currency.id, 17, "raw.orders.amount"),
        _fault(fanout.id, 42, "marts.daily_revenue", rows=0, commit="abc123"),
        _fault(missing.id, 36, "raw.orders", seed=99),
    ]
    checks = [
        Check(12, "raw.orders", "currency", "reconciliation", "failed"),
        Check(13, "raw.customers", "customer", "reconciliation", "failed"),
        Check(14, "raw.orders", "amount_range", "range", "failed"),
        Check(20, "raw.orders", "amount_range", "range", "failed"),
        Check(21, "raw.orders", "amount_range", "range", "passed"),
        Check(22, "raw.orders", "amount_range", "range", "failed"),
        Check(22, "raw.orders", "freshness", "freshness", "error"),
        Check(42, "marts.daily_revenue", "counts", "reconciliation", "failed"),
    ]
    anomalies = [
        Signal(14, "raw.orders", "distinct_count", "anomaly"),
        Signal(17, "raw.orders", "distribution", "anomaly"),
        Signal(43, "marts.daily_revenue", "distribution", "anomaly"),
    ]
    result = score_seed(42, [currency, fanout, missing], fault_log, checks, anomalies)

    late, on_time, absent = result.trials
    assert (late.first_fault_tick, late.delay_ticks, late.detected_in_time) == (13, 4, False)
    assert on_time.detection == Signal(42, "marts.daily_revenue", "reconciliation", "check")
    assert on_time.detected_in_time
    assert absent.first_fault_tick is None
    assert result.false_positives == [checks[0], checks[1], checks[5]]
    metrics = aggregate([result])
    assert metrics.recall == pytest.approx(1 / 3)
    assert metrics.false_positive_rate == pytest.approx(3 / 7)
    assert metrics.check_errors == 1
    assert metrics.mttd_ticks == 2


def test_report_gate_and_output(tmp_path: Path) -> None:
    catalog = load_scenarios(SCENARIOS_DIR)
    scenario = catalog["revenue_join_fanout"]
    checks = [
        Check(42, "marts.daily_revenue", "count", "reconciliation", "failed"),
        *(Check(tick, "raw.payments", "happy", "freshness", "passed") for tick in range(18)),
        Check(42, "raw.payments", "late", "freshness", "failed"),
    ]
    result = score_seed(
        42, [scenario], [_fault(scenario.id, 42, "marts.daily_revenue")], checks, []
    )
    metrics = aggregate([result])
    thresholds = Thresholds(detection_recall=0.9, false_positive_rate=0.05, mttd_ticks=2)
    gates = thresholds.evaluate(metrics)
    assert gates == {"detection_recall": True, "false_positive_rate": False, "mttd_ticks": True}
    assert not any(thresholds.evaluate(aggregate([])).values())
    report = Report(
        "2026-12-07",
        "abcdef0",
        True,
        metrics,
        thresholds.model_dump(),
        gates,
        [Replay(42, 48, result, 528, 1, 1)],
    )
    markdown, structured = report.write(tmp_path)
    assert markdown.name == "2026-12-07-abcdef0.md"
    assert "| False-positive rate | 5.00% (1/20 checks) | < 5% | Fail |" in markdown.read_text()
    payload = json.loads(structured.read_text())
    assert payload["passed"] is False
    assert payload["dirty"] is True
    assert payload["replays"][0]["detections"]["trials"][0]["delay_ticks"] == 0
    assert payload["replays"][0]["detections"]["false_positives"][0]["rule"] == "late"


def test_counts_incident_ids_once_per_effective_fault() -> None:
    catalog = load_scenarios(SCENARIOS_DIR)
    drift = catalog["schema_drift_amount"]
    fanout = catalog["revenue_join_fanout"]
    absent = catalog["late_payments"]
    root, downstream = "raw.orders", "staging.stg_orders"
    result = score_seed(
        42,
        [drift, fanout, absent],
        [
            _fault(drift.id, 30, root),
            _fault(drift.id, 31, downstream),
            _fault(fanout.id, 42, "marts.daily_revenue", commit="fixture"),
        ],
        [Check(42, "marts.daily_revenue", "fanout", "reconciliation", "passed", "ignored")],
        [
            Signal(30, root, "schema_change", "anomaly", "incident-a", root),
            Signal(31, downstream, "null_rate", "anomaly", "incident-a", root),
            Signal(32, root, "volume", "anomaly", "unrelated-kind", root),
            Signal(38, downstream, "null_rate", "anomaly", "outside-window", root),
        ],
    )

    trial = result.trials[0]
    assert trial.incidents == (IncidentAttribution("incident-a", root, (root, downstream)),)
    assert aggregate([result]).mean_incidents_per_fault == 0.5
    assert aggregate([]).mean_incidents_per_fault is None
