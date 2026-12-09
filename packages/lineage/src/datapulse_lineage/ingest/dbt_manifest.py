"""Read and persist table lineage from a dbt manifest."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import LAYERS, Dataset
from datapulse_core.errors import InvalidInputError
from datapulse_core.models import Severity, literal_values
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.repository import LineageRepository

__all__ = ["DbtLineage", "import_dbt_lineage", "load_dbt_lineage"]

_RELATIONS = {"model", "source", "seed", "snapshot"}
_SEVERITIES = literal_values(Severity)


class _Config(BaseModel):
    meta: dict[str, object] | None = None


class _Dependencies(BaseModel):
    nodes: list[str] = Field(default_factory=list[str])


class _Resource(BaseModel):
    resource_type: str
    name: str
    schema_name: str | None = Field(default=None, alias="schema")
    alias: str | None = None
    identifier: str | None = None
    description: str | None = None
    meta: dict[str, object] | None = None
    source_meta: dict[str, object] | None = None
    config: _Config = Field(default_factory=_Config)
    depends_on: _Dependencies = Field(default_factory=_Dependencies)


class _Manifest(BaseModel):
    nodes: dict[str, _Resource]
    sources: dict[str, _Resource] = Field(default_factory=dict[str, _Resource])


@dataclass(frozen=True, slots=True)
class DbtLineage:
    """The relations and directed dependencies declared by one manifest."""

    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]


def load_dbt_lineage(path: str | Path) -> DbtLineage:
    """Read and validate a manifest before any database writes."""
    try:
        manifest = _Manifest.model_validate_json(Path(path).read_bytes())
    except (OSError, ValidationError) as exc:
        raise InvalidInputError(f"cannot load dbt manifest {path}") from exc
    resources = manifest.nodes | manifest.sources
    nodes: dict[str, Node] = {}
    seen: dict[str, str] = {}
    for unique_id, resource in sorted(resources.items()):
        if resource.resource_type not in _RELATIONS:
            continue
        node = _relation_node(unique_id, resource)
        if node.node_id in seen:
            raise InvalidInputError(
                "dbt resources map to the same lineage node",
                context={"node_id": node.node_id, "resources": [seen[node.node_id], unique_id]},
            )
        nodes[unique_id] = node
        seen[node.node_id] = unique_id

    edges: list[Edge] = []
    for unique_id, node in nodes.items():
        for parent in sorted(set(resources[unique_id].depends_on.nodes)):
            if parent not in resources:
                raise InvalidInputError(
                    "dbt manifest dependency is missing",
                    context={"resource": unique_id, "dependency": parent},
                )
            if parent in nodes:
                edges.append(Edge(nodes[parent].node_id, node.node_id, "dbt"))
    return DbtLineage(tuple(nodes.values()), tuple(edges))


def _relation_node(unique_id: str, resource: _Resource) -> Node:
    schema = resource.schema_name
    if resource.resource_type == "source":
        layer = schema if schema in LAYERS else "source"
        name = resource.identifier or resource.name
    else:
        if schema not in LAYERS:
            raise InvalidInputError(
                "dbt model, seed or snapshot has an unsupported lineage schema",
                context={"resource": unique_id, "schema": schema},
            )
        layer = schema
        name = resource.alias or resource.name

    metadata: Mapping[str, object] = (
        (resource.source_meta or {}) | (resource.meta or {}) | (resource.config.meta or {})
    )
    attributes: dict[str, object] = {}
    owner = metadata.get("owner")
    if isinstance(owner, str) and owner.strip():
        attributes["owner"] = owner.strip()
    severity = metadata.get("sla_severity")
    if isinstance(severity, str) and severity in _SEVERITIES:
        attributes["sla_severity"] = severity
    if resource.description and resource.description.strip():
        attributes["description"] = resource.description.strip()
    return Node(f"{layer}.{name}", attributes=attributes)


def import_dbt_lineage(session: Session, lineage: DbtLineage) -> None:
    """Update relations and their incoming dbt edges in the caller's transaction."""
    if not lineage.nodes:
        return
    dataset_keys = {
        row.node_id: row.id
        for row in session.execute(
            select(Dataset.node_id, Dataset.id).where(
                Dataset.node_id.in_({node.node_id for node in lineage.nodes})
            )
        )
    }
    repository = LineageRepository(session)
    node_keys = {
        node.node_id: repository.upsert_node(
            Node(node.node_id, dataset_keys.get(node.node_id), node.attributes)
        )
        for node in lineage.nodes
    }
    incoming: dict[UUID, set[UUID]] = {key: set() for key in node_keys.values()}
    for edge in lineage.edges:
        incoming[node_keys[edge.downstream]].add(node_keys[edge.upstream])
    repository.sync_incoming_edges("dbt", incoming)
