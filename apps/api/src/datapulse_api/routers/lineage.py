"""Browse the versioned dependency graph and downstream impact."""

from collections.abc import Mapping
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from datapulse_api.auth import require_role
from datapulse_api.deps import DbSession
from datapulse_core.db.tables import Dataset
from datapulse_core.models import Severity
from datapulse_lineage.graph import Edge
from datapulse_lineage.queries import GraphSlice, LineageLevel, LineageQueries, SlaMetadata
from datapulse_lineage.repository import LineageGraphCache

router = APIRouter(
    prefix="/lineage", tags=["lineage"], dependencies=[Depends(require_role("viewer"))]
)


class NodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    node_id: str
    dataset_id: UUID | None
    kind: str
    layer: str
    parent_node_id: str | None
    attributes: Mapping[str, object]


class GraphOut(BaseModel):
    version: int
    root: str | None
    nodes: tuple[NodeOut, ...]
    edges: tuple[Edge, ...]


class PathOut(BaseModel):
    version: int
    path: tuple[str, ...]


class ImpactNodeOut(NodeOut):
    owner: str | None
    sla_severity: Severity | None


class BlastRadiusOut(BaseModel):
    version: int
    root: str
    nodes: tuple[ImpactNodeOut, ...]
    owners: tuple[str, ...]
    max_sla_severity: Severity | None


def get_queries(request: Request) -> LineageQueries:
    cache = cast(LineageGraphCache, request.app.state.lineage_cache)
    return LineageQueries(cache.get())


Queries = Annotated[LineageQueries, Depends(get_queries)]
Depth = Annotated[int | None, Query(ge=0)]


def _graph_response(graph: GraphSlice, root: str | None) -> GraphOut:
    return GraphOut(
        version=graph.version,
        root=root,
        nodes=tuple(NodeOut.model_validate(node) for node in graph.nodes),
        edges=graph.edges,
    )


@router.get("/graph")
def read_graph(
    queries: Queries,
    root: str | None = None,
    depth: Depth = None,
    level: LineageLevel = "table",
) -> GraphOut:
    """Return the full lineage graph or a neighborhood around a root."""
    return _graph_response(queries.graph(root, depth, level), root)


@router.get("/path")
def read_path(queries: Queries, source: str, target: str) -> PathOut:
    """Return a shortest directed dependency path between two existing nodes."""
    return PathOut(version=queries.version, path=queries.path(source, target))


@router.get("/{node_id}/upstream")
def read_upstream(node_id: str, queries: Queries, depth: Depth = None) -> GraphOut:
    """Return the dependencies that feed the requested node."""
    return _graph_response(queries.upstream(node_id, depth), node_id)


@router.get("/{node_id}/downstream")
def read_downstream(node_id: str, queries: Queries, depth: Depth = None) -> GraphOut:
    """Return the consumers that depend on the requested node."""
    return _graph_response(queries.downstream(node_id, depth), node_id)


@router.get("/{node_id}/blast-radius")
def read_blast_radius(node_id: str, queries: Queries, session: DbSession) -> BlastRadiusOut:
    """Return downstream consumers, their owners and their highest SLA severity."""

    def load_catalog(relations: set[str]) -> dict[str, SlaMetadata]:
        rows = session.execute(
            select(Dataset.node_id, Dataset.owner, Dataset.settings).where(
                Dataset.node_id.in_(relations)
            )
        )
        return {
            name: SlaMetadata.from_values(owner, settings.get("sla_severity"))
            for name, owner, settings in rows
        }

    radius = queries.blast_radius(node_id, load_catalog=load_catalog)
    return BlastRadiusOut(
        version=radius.version,
        root=radius.root,
        nodes=tuple(
            ImpactNodeOut.model_validate(
                NodeOut.model_validate(impact.node).model_dump()
                | {"owner": impact.owner, "sla_severity": impact.sla_severity}
            )
            for impact in radius.nodes
        ),
        owners=radius.owners,
        max_sla_severity=radius.max_sla_severity,
    )
