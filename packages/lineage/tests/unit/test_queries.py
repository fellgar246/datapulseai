"""Check dependency direction, graph levels, paths and impact metadata."""

import pytest

from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_lineage.graph import Edge, LineageGraph, Node
from datapulse_lineage.queries import GraphSlice, LineageQueries, SlaMetadata

pytestmark = pytest.mark.unit

SOURCE = "source.orders"
RAW = "raw.orders"
STAGING = "staging.stg_orders"
MART = "marts.daily_revenue"
SIBLING = "staging.stg_refunds"


@pytest.fixture
def queries() -> LineageQueries:
    return LineageQueries(
        LineageGraph(
            42,
            [
                Node(SOURCE),
                Node(RAW),
                Node(STAGING),
                Node(MART, attributes={"owner": "commerce", "sla_severity": "high"}),
                Node(SIBLING, attributes={"owner": "finance", "sla_severity": "low"}),
                Node(f"{RAW}.amount"),
                Node(f"{STAGING}.amount"),
                Node(f"{MART}.revenue"),
                Node("raw.loop_a"),
                Node("raw.loop_b"),
            ],
            [
                Edge(SOURCE, RAW, "openlineage"),
                Edge(RAW, STAGING, "dbt"),
                Edge(RAW, STAGING, "openlineage"),
                Edge(RAW, SIBLING, "dbt"),
                Edge(STAGING, MART, "dbt"),
                Edge(f"{RAW}.amount", f"{STAGING}.amount", "sqlglot"),
                Edge(f"{STAGING}.amount", f"{MART}.revenue", "sqlglot"),
                Edge("raw.loop_a", "raw.loop_b", "dbt"),
                Edge("raw.loop_b", "raw.loop_a", "dbt"),
            ],
        )
    )


def _ids(graph: GraphSlice) -> set[str]:
    return {node.node_id for node in graph.nodes}


def test_graph_depth_and_parallel_origins(queries: LineageQueries) -> None:
    graph = queries.graph(STAGING, depth=1)

    assert graph.version == 42
    assert _ids(graph) == {RAW, STAGING, MART}
    assert set(graph.edges) == {
        Edge(RAW, STAGING, "dbt"),
        Edge(RAW, STAGING, "openlineage"),
        Edge(STAGING, MART, "dbt"),
    }
    assert _ids(queries.upstream(MART, depth=1)) == {MART, STAGING}
    assert _ids(queries.downstream(SOURCE, depth=0)) == {SOURCE}
    assert _ids(queries.downstream(SOURCE)) == {SOURCE, RAW, STAGING, MART, SIBLING}
    assert _ids(queries.downstream("raw.loop_a")) == {"raw.loop_a", "raw.loop_b"}
    assert all(node.kind != "column" for node in queries.graph().nodes)
    with pytest.raises(InvalidInputError, match="requires a root"):
        queries.graph(depth=1)
    with pytest.raises(InvalidInputError, match="nonnegative"):
        queries.upstream(RAW, depth=-1)


def test_columns_include_parent_context_in_graph_views(queries: LineageQueries) -> None:
    assert _ids(queries.graph(STAGING, depth=1, level="column")) == {
        RAW,
        STAGING,
        MART,
        f"{RAW}.amount",
        f"{STAGING}.amount",
        f"{MART}.revenue",
    }
    assert _ids(queries.graph(f"{MART}.revenue", depth=1, level="column")) == {
        STAGING,
        MART,
        f"{STAGING}.amount",
        f"{MART}.revenue",
    }
    assert _ids(queries.upstream(f"{MART}.revenue", depth=1)) == {
        f"{STAGING}.amount",
        f"{MART}.revenue",
    }
    assert {node.kind for node in queries.graph(level="column").nodes} == {
        "source",
        "table",
        "column",
    }
    with pytest.raises(InvalidInputError, match="requires level=column"):
        queries.graph(f"{MART}.revenue")


def test_path_is_shortest_directed_and_handles_disconnected_nodes(queries: LineageQueries) -> None:
    assert queries.path(SOURCE, MART) == (SOURCE, RAW, STAGING, MART)
    assert queries.path(MART, SOURCE) == ()
    assert queries.path(SOURCE, "raw.loop_a") == ()
    assert queries.path(RAW, f"{STAGING}.amount") == ()
    assert queries.path(MART, MART) == (MART,)
    with pytest.raises(NotFoundError, match="lineage node not found"):
        queries.path(SOURCE, "raw.missing")


def test_blast_radius_uses_catalog_and_column_parent_metadata(queries: LineageQueries) -> None:
    def load_catalog(relations: set[str]) -> dict[str, SlaMetadata]:
        assert relations == {RAW, STAGING, MART, SIBLING}
        return {MART: SlaMetadata("analytics", "critical"), SIBLING: SlaMetadata(None, "medium")}

    radius = queries.blast_radius(SOURCE, load_catalog=load_catalog)

    assert radius.root == SOURCE
    assert radius.owners == ("analytics", "finance")
    assert radius.max_sla_severity == "critical"
    assert {
        impact.node.node_id: (impact.owner, impact.sla_severity) for impact in radius.nodes
    } == {
        RAW: (None, None),
        STAGING: (None, None),
        MART: ("analytics", "critical"),
        SIBLING: ("finance", "medium"),
    }
    column_radius = queries.blast_radius(f"{RAW}.amount")
    assert column_radius.owners == ("commerce",)
    assert column_radius.max_sla_severity == "high"
    assert queries.blast_radius(MART).nodes == ()
    assert queries.blast_radius("raw.loop_a").max_sla_severity is None
