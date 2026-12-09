"""Lineage names and graph projection."""

from typing import cast

import pytest

from datapulse_core.errors import InvalidInputError
from datapulse_core.models import LineageOrigin
from datapulse_lineage.graph import Edge, LineageGraph, Node

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("node_id", "layer", "kind", "parent"),
    [
        ("source.orders", "source", "source", None),
        ("raw.orders", "raw", "table", None),
        ("staging.stg_orders.customer_id", "staging", "column", "staging.stg_orders"),
        ("marts.daily_revenue", "marts", "table", None),
        ("source.orders.amount", "source", "column", "source.orders"),
    ],
)
def test_node_identity(node_id: str, layer: str, kind: str, parent: str | None) -> None:
    node = Node(node_id)
    assert (node.layer, node.kind, node.parent_node_id) == (layer, kind, parent)


@pytest.mark.parametrize(
    "value",
    [
        "orders",
        "sandbox.orders",
        "RAW.orders",
        "raw.order-lines",
        "raw.orders.",
        "raw.a.b.c",
        "raw.orders\n",
    ],
)
def test_node_rejects_invalid_names(value: str) -> None:
    with pytest.raises(InvalidInputError, match="lineage node IDs"):
        Node(value)


def test_edge_validates_endpoints_and_origin() -> None:
    with pytest.raises(InvalidInputError, match="lineage node IDs"):
        Edge("source.orders", "orders", "openlineage")
    with pytest.raises(InvalidInputError, match="itself"):
        Edge("raw.orders", "raw.orders", "dbt")
    with pytest.raises(InvalidInputError, match="invalid lineage edge origin"):
        Edge("raw.orders", "staging.stg_orders", cast(LineageOrigin, "manual"))


def test_networkx_copy_does_not_share_topology_or_nested_attributes() -> None:
    attrs = {"description": {"en": "Orders"}}
    order = Node("raw.orders", attributes=attrs)
    reporting = Node("staging.stg_orders")
    snap = LineageGraph(7, [order, reporting], [Edge(order.node_id, reporting.node_id, "dbt")])
    attrs["description"]["en"] = "changed before export"
    graph = snap.to_networkx()
    assert graph.is_directed()
    assert graph.nodes[order.node_id]["attributes"]["description"]["en"] == "Orders"
    assert graph.edges[order.node_id, reporting.node_id, "dbt"]["origin"] == "dbt"
    graph.nodes[order.node_id]["attributes"]["description"]["en"] = "changed after export"
    graph.remove_node(reporting.node_id)
    fresh_copy = snap.to_networkx()
    assert snap.version == 7
    assert fresh_copy.has_edge(order.node_id, reporting.node_id, "dbt")
    assert fresh_copy.nodes[order.node_id]["attributes"]["description"]["en"] == "Orders"
