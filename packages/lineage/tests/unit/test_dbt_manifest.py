"""Convert dbt artifact identities, metadata and relation dependencies."""

import json
from pathlib import Path

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_lineage.graph import Edge
from datapulse_lineage.ingest.dbt_manifest import load_dbt_lineage

pytestmark = pytest.mark.unit


def _write(path: Path, **manifest: object) -> Path:
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def test_loads_relations_with_physical_names_and_metadata(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "manifest.json",
        sources={
            "source.shop.raw.orders": {
                "resource_type": "source",
                "name": "orders",
                "schema": "raw",
                "identifier": "shop_orders",
                "description": "  Extracted orders  ",
                "source_meta": {"owner": "commerce"},
                "meta": {"owner": "ingestion"},
            },
            "source.shop.crm.customers": {
                "resource_type": "source",
                "name": "customers",
                "schema": "crm",
                "source_meta": {"owner": "crm"},
            },
        },
        nodes={
            "model.shop.orders": {
                "resource_type": "model",
                "name": "orders",
                "alias": "stg_orders",
                "schema": "staging",
                "description": "Normalized orders",
                "meta": {"owner": "old", "sla_severity": "medium"},
                "config": {"meta": {"owner": " new ", "sla_severity": "high"}},
                "depends_on": {
                    "nodes": [
                        "source.shop.raw.orders",
                        "source.shop.crm.customers",
                        "source.shop.raw.orders",
                        "seed.shop.categories",
                    ],
                    "macros": ["macro.shop.not_a_node"],
                },
            },
            "seed.shop.categories": {
                "resource_type": "seed",
                "schema": "raw",
                "name": "categories",
            },
            "snapshot.shop.customer_history": {
                "resource_type": "snapshot",
                "schema": "staging",
                "name": "customer_history",
                "depends_on": {"nodes": ["source.shop.crm.customers"]},
            },
            "test.shop.orders": {
                "resource_type": "test",
                "name": "unique_orders",
                "depends_on": {"nodes": ["model.shop.orders"]},
            },
            "analysis.shop.orders": {"resource_type": "analysis", "name": "orders_summary"},
            "model.shop.standalone": {
                "resource_type": "model",
                "schema": "marts",
                "name": "standalone",
                "description": "",
                "meta": {"owner": " ", "sla_severity": "urgent"},
                "depends_on": {"nodes": ["analysis.shop.orders"]},
            },
        },
    )

    lineage = load_dbt_lineage(path)
    nodes = {node.node_id: node for node in lineage.nodes}
    assert set(nodes) == {
        "raw.shop_orders",
        "source.customers",
        "raw.categories",
        "staging.stg_orders",
        "staging.customer_history",
        "marts.standalone",
    }
    assert nodes["raw.shop_orders"].attributes == {
        "owner": "ingestion",
        "description": "Extracted orders",
    }
    assert nodes["source.customers"].attributes == {"owner": "crm"}
    assert nodes["staging.stg_orders"].attributes == {
        "owner": "new",
        "description": "Normalized orders",
        "sla_severity": "high",
    }
    assert not nodes["marts.standalone"].attributes
    assert set(lineage.edges) == {
        Edge("raw.shop_orders", "staging.stg_orders", "dbt"),
        Edge("source.customers", "staging.stg_orders", "dbt"),
        Edge("raw.categories", "staging.stg_orders", "dbt"),
        Edge("source.customers", "staging.customer_history", "dbt"),
    }


def test_rejects_unreadable_or_malformed_manifest(tmp_path: Path) -> None:
    path = tmp_path / "manifest.json"
    with pytest.raises(InvalidInputError, match="cannot load dbt manifest"):
        load_dbt_lineage(path)
    path.write_text("not JSON", encoding="utf-8")
    with pytest.raises(InvalidInputError, match="cannot load dbt manifest"):
        load_dbt_lineage(path)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schema": "warehouse"}, "unsupported lineage schema"),
        ({"depends_on": {"nodes": ["source.shop.raw.missing"]}}, "dependency is missing"),
        ({"alias": "other"}, "same lineage node"),
    ],
)
def test_rejects_lost_dependencies_and_ambiguous_ids(
    tmp_path: Path, changes: dict[str, object], message: str
) -> None:
    model = {"resource_type": "model", "schema": "staging"}
    path = _write(
        tmp_path / "manifest.json",
        nodes={
            "model.shop.orders": {**model, "name": "orders", **changes},
            "model.shop.other": {**model, "name": "other"},
        },
    )
    with pytest.raises(InvalidInputError, match=message):
        load_dbt_lineage(path)
