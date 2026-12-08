from pathlib import Path
from textwrap import dedent

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_quality.loader import load_rule_file, load_rules
from datapulse_quality.schema import AcceptedValuesRule, RangeRule, ReconciliationRule

pytestmark = pytest.mark.unit


def _write(path: Path, yaml: str) -> Path:
    path.write_text(dedent(yaml).lstrip("\n"), encoding="utf-8")
    return path


def test_loads_each_rule_type_and_resolves_severity(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "orders.yaml",
        """
        dataset: staging.stg_orders
        owner: data-commerce
        defaults:
          severity: high
        rules:
          - {id: required, type: not_null, column: order_id}
          - {id: distinct, type: unique, column: order_id, severity: critical}
          - {id: permitted, type: accepted_values, column: status, values: [placed, 2, false, 2.5]}
          - {id: price_range, type: range, column: amount, min: 0}
          - {id: currency_code, type: regex, column: currency, pattern: '^[A-Z]{3}$'}
          - {id: table_volume, type: row_count, max: 10000}
          - {id: recent, type: freshness, column: created_at, max_lag: 2h}
          - {id: customer_link, type: referential, column: customer_id,
             ref: staging.stg_customers.customer_id}
          - {id: reconcile, type: reconciliation, left: select 1, right: select 1,
             tolerance_pct: 0.5}
          - {id: extra, type: custom_sql, sql: select 1}
        """,
    )

    document = load_rule_file(path)
    assert document.dataset == "staging.stg_orders"
    assert document.owner == "data-commerce"
    assert [rule.type for rule in document.rules] == [
        "not_null",
        "unique",
        "accepted_values",
        "range",
        "regex",
        "row_count",
        "freshness",
        "referential",
        "reconciliation",
        "custom_sql",
    ]
    assert [rule.severity for rule in document.rules] == ["high", "critical", *["high"] * 8]
    values = document.rules[2]
    assert isinstance(values, AcceptedValuesRule)
    assert values.values == ["placed", 2, False, 2.5]
    assert isinstance(document.rules[3], RangeRule)
    assert isinstance(document.rules[8], ReconciliationRule)


def test_shipped_rule_files_load_in_filename_order() -> None:
    root = Path(__file__).resolve().parents[4]
    rule_sets = load_rules(root / "rules")

    assert [item.dataset for item in rule_sets] == [
        "marts.daily_revenue",
        "raw.orders",
        "raw.payments",
        "staging.stg_orders",
    ]
    assert sum(len(item.rules) for item in rule_sets) == 6


@pytest.mark.parametrize(
    ("document", "line", "field", "reason"),
    [
        ("dataset: orders\nrules: []", 1, "dataset", "expected schema.table"),
        ("dataset: raw.orders\nowner: 3\nrules: []", 2, "owner", "valid string"),
        (
            "dataset: raw.orders\ndefaults: {severity: invalid}\nrules: []",
            2,
            "defaults.severity",
            "low",
        ),
        ("dataset: raw.orders\nrules: wrong", 2, "rules", "valid list"),
        ("dataset: raw.orders\nrules:\n  - invalid", 3, "rules.0", "dictionary"),
        ("dataset: raw.orders\nrules:\n  - id: x", 3, "rules.0.type", "extract tag"),
        (
            "dataset: raw.orders\nrules:\n  - id: x\n    type: contract",
            4,
            "rules.0.type",
            "does not match",
        ),
        (
            "dataset: raw.orders\nrules:\n  - id: x\n    type: unique",
            3,
            "rules.0.column",
            "Field required",
        ),
        (
            "dataset: raw.orders\nrules:\n  - id: x\n    type: unique\n    column: a.b",
            5,
            "rules.0.column",
            "invalid column",
        ),
        (
            "dataset: raw.orders\nrules:\n  - {id: x, type: unique, column: id, typo: 1}",
            3,
            "rules.0.typo",
            "Extra inputs",
        ),
        (
            "dataset: raw.orders\nrules:\n  - {id: x, type: range, column: age, min: 5, max: 2}",
            3,
            "rules.0",
            "min must be",
        ),
        ("dataset: raw.orders\nrules:\n  - {id: x, type: row_count}", 3, "rules.0", "at least one"),
        (
            "dataset: raw.orders\nrules:\n  - {id: x, type: row_count, min: -1}",
            3,
            "rules.0.min",
            "greater than",
        ),
        (
            "dataset: raw.orders\nrules:\n  - {id: x, type: range, column: age, max: .inf}",
            3,
            "rules.0.max",
            "finite",
        ),
        (
            "dataset: raw.orders\nrules:\n  - {id: x, type: freshness, column: date, max_lag: 0h}",
            3,
            "rules.0.max_lag",
            "pattern",
        ),
        (
            "dataset: raw.orders\nrules:\n"
            "  - {id: x, type: referential, column: id, ref: customers.id}",
            3,
            "rules.0.ref",
            "table reference",
        ),
        (
            "dataset: raw.orders\nrules:\n"
            "  - {id: x, type: accepted_values, column: id, values: []}",
            3,
            "rules.0.values",
            "at least 1",
        ),
    ],
)
def test_schema_errors_identify_the_yaml_field_and_line(
    tmp_path: Path, document: str, line: int, field: str, reason: str
) -> None:
    path = _write(tmp_path / "orders.yaml", document)

    with pytest.raises(InvalidInputError) as error:
        load_rule_file(path)

    assert str(error.value).startswith(f"{path}:{line}: ")
    assert error.value.context["line"] == line
    assert error.value.context["field"] == field
    assert reason in str(error.value)


@pytest.mark.parametrize(
    ("document", "line", "reason"),
    [
        ("", 1, "expected a YAML document"),
        ("dataset: raw.orders\nrules: ]", 2, "expected the node content"),
        ("dataset: raw.orders\nrules: !!map missing", 2, "expected a mapping"),
        ("dataset: raw.orders\nrules: !!int wrong", 2, "invalid literal"),
        ("dataset: raw.orders\nrules: []\n\x00", 3, "special characters"),
        ("dataset: raw.orders\nrules: []\nrules: []", 3, "duplicate key"),
    ],
)
def test_yaml_errors_identify_the_file_and_line(
    tmp_path: Path, document: str, line: int, reason: str
) -> None:
    path = _write(tmp_path / "orders.yaml", document)

    with pytest.raises(InvalidInputError) as error:
        load_rule_file(path)

    assert str(error.value).startswith(f"{path}:{line}: ")
    assert reason in str(error.value)


def test_reports_missing_and_unreadable_files(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"
    unreadable = tmp_path / "unreadable.yaml"
    unreadable.write_bytes(b"dataset: raw.orders\n\xff")

    with pytest.raises(InvalidInputError, match=r"missing\.yaml:1: cannot read the file"):
        load_rule_file(missing)
    with pytest.raises(InvalidInputError, match=r"unreadable\.yaml:2: file must be valid UTF-8"):
        load_rule_file(unreadable)


def test_rejects_duplicate_ids_in_one_file(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "orders.yaml",
        """
        dataset: raw.orders
        rules:
          - {id: duplicate, type: unique, column: order_id}
          - {id: duplicate, type: not_null, column: order_id}
        """,
    )

    with pytest.raises(InvalidInputError) as error:
        load_rule_file(path)

    assert str(error.value) == (
        f"{path}:4: rules.1.id: duplicate rule ID 'duplicate' (first declared at {path}:3)"
    )


def test_rejects_duplicate_ids_across_files_and_defaults_to_medium(tmp_path: Path) -> None:
    first = _write(
        tmp_path / "a.yaml",
        "dataset: raw.orders\nrules:\n  - {id: check, type: unique, column: order_id}",
    )
    second = _write(
        tmp_path / "b.yaml",
        "dataset: raw.payments\nrules:\n  - {id: check, type: row_count, min: 1}",
    )

    assert load_rule_file(first).rules[0].severity == "medium"
    assert load_rule_file(second).rules[0].severity == "medium"
    with pytest.raises(InvalidInputError) as error:
        load_rules(tmp_path)

    assert str(error.value) == (
        f"{second}:3: rules.0.id: duplicate rule ID 'check' (first declared at {first}:3)"
    )
