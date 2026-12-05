import json
from pathlib import Path
from typing import Any

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_core.warehouse.duckdb import DuckDBWarehouse
from datapulse_quality.compiler import compile_rule
from datapulse_quality.dbt_import import load_dbt_rules
from datapulse_quality.schema import AcceptedValuesRule, ReferentialRule, UniqueRule

pytestmark = pytest.mark.unit

MODEL = "model.shopflow.orders"
TARGET = "model.shopflow.customers"
SOURCE = "source.shopflow.raw.accounts"


def _manifest(tmp_path: Path, tests: dict[str, dict[str, Any]]) -> Path:
    nodes = {
        MODEL: {
            "resource_type": "model",
            "name": "orders",
            "alias": "stg_orders",
            "schema": "staging",
        },
        TARGET: {
            "resource_type": "model",
            "name": "customers",
            "alias": "client_index",
            "schema": "marts",
        },
        **tests,
    }
    sources = {
        SOURCE: {
            "resource_type": "source",
            "name": "accounts",
            "identifier": "customer_accounts",
            "schema": "raw",
        },
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"nodes": nodes, "sources": sources}), encoding="utf-8")
    return path


def _test_node(
    name: str,
    *,
    arguments: dict[str, object] | None = None,
    dependencies: list[str] | None = None,
    severity: str = "ERROR",
) -> dict[str, Any]:
    return {
        "resource_type": "test",
        "name": name,
        "attached_node": MODEL,
        "test_metadata": {"name": name, "kwargs": {"column_name": "key", **(arguments or {})}},
        "depends_on": {"nodes": dependencies or [MODEL]},
        "config": {"severity": severity},
    }


def test_converts_all_four_types_with_stable_keys_and_physical_table_names(tmp_path: Path) -> None:
    rules = load_dbt_rules(
        _manifest(
            tmp_path,
            {
                "test.shopflow.4": _test_node(
                    "unique", arguments={"column_name": "row(key, region)"}
                ),
                "test.shopflow.3": _test_node("not_null"),
                "test.shopflow.2": _test_node(
                    "relationships",
                    arguments={"field": "client_id", "to": "ref('customers')"},
                    dependencies=[TARGET, MODEL],
                ),
                "test.shopflow.1": _test_node(
                    "accepted_values",
                    arguments={"values": [1, "west"]},
                    severity="WARN",
                ),
            },
        )
    )

    assert [item.dataset.qualified for item in rules] == ["staging.stg_orders"] * 4
    assert [item.rule.id for item in rules] == [
        f"dbt:test.shopflow.{index}" for index in range(1, 5)
    ]
    assert [item.rule.type for item in rules] == [
        "accepted_values",
        "referential",
        "not_null",
        "unique",
    ]
    accepted, relationship, required, unique = [item.rule for item in rules]
    assert isinstance(accepted, AcceptedValuesRule)
    assert accepted.values == ["1", "west"]
    assert accepted.severity == "medium"
    assert isinstance(relationship, ReferentialRule)
    assert relationship.ref == "marts.client_index.client_id"
    assert required.severity == "high"
    assert isinstance(unique, UniqueRule)
    assert unique.column == ["key", "region"]


def test_relationships_preserve_source_identifiers_and_self_references(tmp_path: Path) -> None:
    to_source = _test_node(
        "relationships",
        arguments={"field": '"account_id"', "to": "source('raw', 'accounts')"},
        dependencies=[MODEL, SOURCE],
    )
    to_self = _test_node("relationships", arguments={"field": "key", "to": "ref('orders')"})
    fixed = _test_node("relationships", arguments={"field": "id", "to": "raw.customer_accounts"})
    source_required = _test_node("not_null", dependencies=[SOURCE])
    source_required["attached_node"] = None
    rules = load_dbt_rules(
        _manifest(
            tmp_path,
            {
                "1_source": to_source,
                "2_self": to_self,
                "3_fixed": fixed,
                "4_source": source_required,
            },
        )
    )

    assert [item.rule.ref for item in rules if isinstance(item.rule, ReferentialRule)] == [
        "raw.customer_accounts.account_id",
        "staging.stg_orders.key",
        "raw.customer_accounts.id",
    ]
    assert rules[3].dataset.qualified == "raw.customer_accounts"


def test_skips_tests_whose_dbt_options_change_their_semantics(tmp_path: Path) -> None:
    filtered = _test_node("not_null")
    filtered["config"]["where"] = "region = 'MX'"
    expression = _test_node("unique", arguments={"column_name": "concat(key, region)"})
    extension = _test_node("unique")
    extension["test_metadata"]["namespace"] = "my_package"
    unresolved = _test_node(
        "relationships",
        dependencies=[MODEL, "model.shopflow.missing"],
        arguments={"to": "ref('missing')", "field": "key"},
    )
    ambiguous = _test_node(
        "relationships",
        dependencies=[MODEL, SOURCE, TARGET],
        arguments={"to": "ref('customers')", "field": "key"},
    )
    literal = _test_node("accepted_values", arguments={"quote": False, "values": [1, 2.5]})
    unsupported_literal = _test_node("accepted_values", arguments={"quote": False, "values": ["x"]})
    rules = load_dbt_rules(
        _manifest(
            tmp_path,
            {
                "1_filtered": filtered,
                "2_expression": expression,
                "3_extension": extension,
                "4_unresolved": unresolved,
                "5_ambiguous": ambiguous,
                "6_literal": literal,
                "7_unsupported_literal": unsupported_literal,
                "8_non_builtin": _test_node("custom_test"),
            },
        )
    )

    assert len(rules) == 1
    rule = rules[0].rule
    assert isinstance(rule, AcceptedValuesRule)
    assert rule.values == [1, 2.5]


def test_imported_composite_unique_compiles_and_preserves_null_tuple_semantics(
    tmp_path: Path,
) -> None:
    [item] = load_dbt_rules(
        _manifest(
            tmp_path,
            {"composite": _test_node("unique", arguments={"column_name": "row(key, region)"})},
        )
    )
    with DuckDBWarehouse() as warehouse:
        warehouse.execute("CREATE SCHEMA staging")
        warehouse.execute('CREATE TABLE staging.stg_orders ("key" INT, region VARCHAR)')
        warehouse.execute(
            "INSERT INTO staging.stg_orders VALUES (1, 'MX'), (1, 'US'), (2, NULL), (2, NULL)"
        )
        observation = compile_rule(item.dataset, item.rule).evaluate(warehouse)

    assert not observation.passed
    assert observation.observed_value == 2
    assert observation.failing_rows == [{"key": 2, "region": None}] * 2


def test_skips_unrepresentable_arguments_and_nonphysical_datasets(tmp_path: Path) -> None:
    invalid_table = _test_node("not_null", dependencies=[TARGET])
    invalid_table["attached_node"] = TARGET
    invalid_model = {
        "resource_type": "model",
        "name": "customers",
        "alias": "customer records",
        "schema": "marts",
    }
    rules = load_dbt_rules(
        _manifest(
            tmp_path,
            {
                TARGET: invalid_model,
                "invalid_table": invalid_table,
                "missing_column": _test_node("unique", arguments={"column_name": None}),
                "missing_values": _test_node("accepted_values"),
                "nested_values": _test_node("accepted_values", arguments={"values": [[]]}),
                "nonfinite_value": _test_node(
                    "accepted_values", arguments={"values": [float("inf")], "quote": False}
                ),
                "missing_target_field": _test_node(
                    "relationships", arguments={"to": "marts.client_index"}
                ),
                "invalid_table_reference": _test_node(
                    "relationships", arguments={"to": "client_index", "field": "id"}
                ),
            },
        )
    )

    assert rules == []


def test_invalid_manifest_reports_its_path(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    path.write_text("{}", encoding="utf-8")

    with pytest.raises(InvalidInputError, match=r"cannot load dbt manifest .*manifest\.json"):
        load_dbt_rules(path)
