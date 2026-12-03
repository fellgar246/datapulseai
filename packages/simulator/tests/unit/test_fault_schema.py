"""Tests for loading and validating fault scenario files."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from datapulse_core.errors import InvalidInputError
from datapulse_simulator.faults import Scenario, load_scenario, load_scenarios
from datapulse_simulator.faults.schema import ChangeUnit, RenameColumn

VALID: dict[str, Any] = {
    "id": "schema_drift_amount",
    "title": "Upstream renames amount to amount_cents",
    "target": "source.orders",
    "start_tick": 30,
    "end_tick": None,
    "mutation": {
        "type": "rename_column",
        "column": "amount",
        "new_name": "amount_cents",
        "transform": "value * 100",
    },
    "ground_truth": {
        "root_node": "source.orders",
        "category": "schema_change",
        "affected": ["raw.orders", "staging.stg_orders", "marts.daily_revenue"],
    },
    "expected": {
        "detection_kinds": ["schema_change", "null_rate"],
        "max_ticks_to_detect": 2,
        "acceptable_actions": ["sql_patch", "backfill"],
    },
}


def _write(tmp_path: Path, data: object, name: str = "schema_drift_amount") -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def _with(**changes: Any) -> dict[str, Any]:
    return {**VALID, **changes}


def _errors(
    tmp_path: Path, data: object, name: str = "schema_drift_amount"
) -> list[dict[str, str]]:
    with pytest.raises(InvalidInputError) as raised:
        load_scenario(_write(tmp_path, data, name))
    errors = raised.value.context["errors"]
    assert isinstance(errors, list)
    return errors  # pyright: ignore[reportUnknownVariableType]


@pytest.mark.unit
def test_a_valid_scenario_loads(tmp_path: Path) -> None:
    scenario = load_scenario(_write(tmp_path, VALID))

    assert scenario.id == "schema_drift_amount"
    assert scenario.dataset == "orders"
    assert scenario.end_tick is None
    assert scenario.mutation == RenameColumn(
        type="rename_column", column="amount", new_name="amount_cents", transform="value * 100"
    )
    assert scenario.ground_truth.affected[-1] == "marts.daily_revenue"
    assert scenario == Scenario.model_validate(VALID)


@pytest.mark.unit
@pytest.mark.parametrize(
    "mutation",
    [
        {"type": "rename_column", "column": "amount", "new_name": "amount_cents"},
        {"type": "duplicate_batch"},
        {"type": "duplicate_batch", "copies": 3},
        {"type": "delay_source", "hours": 6},
        {"type": "null_out", "column": "customer_id", "fraction": 0.3},
        {
            "type": "change_unit",
            "column": "amount",
            "factor": "17.5",
            "where": {"country": "MX"},
            "currency": "MXN",
        },
        {"type": "drop_partition", "column": "country", "value": "BR"},
    ],
)
def test_every_data_mutation_type_validates(tmp_path: Path, mutation: dict[str, Any]) -> None:
    scenario = load_scenario(_write(tmp_path, _with(mutation=mutation)))

    assert scenario.mutation.type == mutation["type"]


@pytest.mark.unit
def test_alter_model_targets_a_transformation(tmp_path: Path) -> None:
    data = _with(
        target="marts.daily_revenue",
        mutation={"type": "alter_model", "model": "daily_revenue", "patch": "fanout.patch"},
    )

    scenario = load_scenario(_write(tmp_path, data))

    assert scenario.dataset is None


@pytest.mark.unit
def test_change_unit_parses_the_factor_exactly(tmp_path: Path) -> None:
    data = _with(mutation={"type": "change_unit", "column": "amount", "factor": "17.35"})

    mutation = load_scenario(_write(tmp_path, data)).mutation

    assert isinstance(mutation, ChangeUnit)
    assert str(mutation.factor) == "17.35"
    assert mutation.where == {}


@pytest.mark.unit
def test_a_missing_mutation_field_is_named(tmp_path: Path) -> None:
    data = _with(mutation={"type": "rename_column", "column": "amount"})

    errors = _errors(tmp_path, data)

    assert errors == [{"field": "mutation.new_name", "message": "Field required"}]


@pytest.mark.unit
def test_the_message_names_the_file_and_the_field(tmp_path: Path) -> None:
    path = _write(tmp_path, _with(start_tick=-1))

    with pytest.raises(InvalidInputError, match=r"schema_drift_amount\.yaml: start_tick: "):
        load_scenario(path)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"mutation": {**VALID["mutation"], "colum": "x"}}, "mutation.colum"),
        ({"owner": "data-team"}, "owner"),
        ({"mutation": {"type": "explode"}}, "mutation"),
        (
            {"mutation": {"type": "null_out", "column": "customer_id", "fraction": 0}},
            "mutation.fraction",
        ),
        (
            {"mutation": {"type": "null_out", "column": "Customer", "fraction": 0.5}},
            "mutation.column",
        ),
        ({"mutation": {"type": "delay_source", "hours": 0}}, "mutation.hours"),
        ({"mutation": {"type": "duplicate_batch", "copies": 1}}, "mutation.copies"),
        ({"mutation": {"type": "change_unit", "column": "amount", "factor": 0}}, "mutation.factor"),
        (
            {
                "mutation": {
                    "type": "change_unit",
                    "column": "amount",
                    "factor": 2,
                    "currency": "mxn",
                }
            },
            "mutation.currency",
        ),
        (
            {"mutation": {**VALID["mutation"], "transform": "__import__('os')"}},
            "mutation.transform",
        ),
        ({"target": "orders"}, "target"),
        ({"target": "warehouse.orders"}, "target"),
        ({"title": "   "}, "title"),
        (
            {"ground_truth": {**VALID["ground_truth"], "category": "gremlins"}},
            "ground_truth.category",
        ),
        (
            {"ground_truth": {**VALID["ground_truth"], "affected": ["raw.orders", "Raw Orders"]}},
            "ground_truth.affected.1",
        ),
        ({"ground_truth": {**VALID["ground_truth"], "affected": []}}, "ground_truth.affected"),
        (
            {"expected": {**VALID["expected"], "detection_kinds": ["vibes"]}},
            "expected.detection_kinds.0",
        ),
        (
            {"expected": {**VALID["expected"], "max_ticks_to_detect": 0}},
            "expected.max_ticks_to_detect",
        ),
        (
            {"expected": {**VALID["expected"], "acceptable_actions": ["pray"]}},
            "expected.acceptable_actions.0",
        ),
    ],
)
def test_invalid_fields_are_reported_by_path(
    tmp_path: Path, changes: dict[str, Any], field: str
) -> None:
    errors = _errors(tmp_path, _with(**changes))

    assert [e["field"] for e in errors] == [field]


@pytest.mark.unit
def test_every_invalid_field_is_reported_at_once(tmp_path: Path) -> None:
    data = {k: v for k, v in VALID.items() if k not in ("title", "expected")}

    fields = {e["field"] for e in _errors(tmp_path, data)}

    assert fields == {"title", "expected"}


@pytest.mark.unit
def test_detection_kinds_accept_anomaly_kinds_and_rule_types(tmp_path: Path) -> None:
    data = _with(
        expected={**VALID["expected"], "detection_kinds": ["volume", "unique", "freshness"]}
    )

    assert load_scenario(_write(tmp_path, data)).expected.detection_kinds == [
        "volume",
        "unique",
        "freshness",
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"start_tick": 10, "end_tick": 9}, "end_tick must not be before start_tick"),
        (
            {"mutation": {**VALID["mutation"], "new_name": "amount"}},
            "new_name must differ from column",
        ),
        ({"target": "staging.stg_orders"}, "must target one of source.customers"),
        ({"target": "source.refunds"}, "must target one of source.customers"),
        (
            {
                "target": "source.orders",
                "mutation": {"type": "alter_model", "model": "daily_revenue", "patch": "x.patch"},
            },
            "must target a staging or marts model",
        ),
    ],
)
def test_inconsistent_scenarios_are_rejected(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    [error] = _errors(tmp_path, _with(**changes))

    assert message in error["message"]


@pytest.mark.unit
def test_a_one_tick_window_is_valid(tmp_path: Path) -> None:
    scenario = load_scenario(_write(tmp_path, _with(start_tick=5, end_tick=5, seed=3)))

    assert (scenario.start_tick, scenario.end_tick, scenario.seed) == (5, 5, 3)


@pytest.mark.unit
def test_the_id_must_match_the_file_name(tmp_path: Path) -> None:
    errors = _errors(tmp_path, VALID, name="other_name")

    assert errors == [{"field": "id", "message": "must match the file name 'other_name'"}]


@pytest.mark.unit
def test_yaml_syntax_errors_report_the_line(tmp_path: Path) -> None:
    path = tmp_path / "broken.yaml"
    path.write_text("id: broken\ntitle: [unclosed\nstart_tick: 1\n", encoding="utf-8")

    with pytest.raises(InvalidInputError, match=r"line \d+, column \d+: not valid YAML"):
        load_scenario(path)


@pytest.mark.unit
@pytest.mark.parametrize("content", ["", "- a\n- b\n", "just text\n"])
def test_a_scenario_must_be_a_mapping(tmp_path: Path, content: str) -> None:
    path = tmp_path / "odd.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(InvalidInputError, match="must be a mapping"):
        load_scenario(path)


@pytest.mark.unit
def test_a_missing_file_is_invalid_input(tmp_path: Path) -> None:
    with pytest.raises(InvalidInputError, match="cannot read the file"):
        load_scenario(tmp_path / "nope.yaml")


@pytest.mark.unit
def test_load_scenarios_reads_a_directory_sorted_by_id(tmp_path: Path) -> None:
    _write(tmp_path, VALID)
    _write(
        tmp_path,
        _with(
            id="late_payments",
            target="source.payments",
            mutation={"type": "delay_source", "hours": 6},
        ),
        name="late_payments",
    )
    (tmp_path / "README.md").write_text("not a scenario", encoding="utf-8")

    scenarios = load_scenarios(tmp_path)

    assert list(scenarios) == ["late_payments", "schema_drift_amount"]
    assert scenarios["late_payments"].dataset == "payments"


@pytest.mark.unit
def test_load_scenarios_fails_on_the_first_invalid_file(tmp_path: Path) -> None:
    _write(tmp_path, VALID)
    _write(tmp_path, _with(id="bad", start_tick="soon"), name="bad")

    with pytest.raises(InvalidInputError, match=r"bad\.yaml: start_tick"):
        load_scenarios(tmp_path)
