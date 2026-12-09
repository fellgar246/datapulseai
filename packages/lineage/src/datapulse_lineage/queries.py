"""Directed dependency queries on a versioned lineage snapshot."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Set
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, cast
from uuid import UUID

import networkx as nx  # pyright: ignore[reportMissingTypeStubs]

from datapulse_core.errors import InvalidInputError, NotFoundError
from datapulse_core.models import LineageOrigin, Severity, literal_values
from datapulse_lineage.graph import Edge, LineageGraph, Node

__all__ = [
    "BlastRadius",
    "GraphSlice",
    "ImpactNode",
    "LineageLevel",
    "LineageQueries",
    "SlaMetadata",
]

_SEVERITIES = literal_values(Severity)
LineageLevel = Literal["table", "column"]


@dataclass(frozen=True, slots=True)
class GraphSlice:
    version: int
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]


@dataclass(frozen=True, slots=True)
class SlaMetadata:
    owner: str | None
    severity: Severity | None

    @classmethod
    def from_values(cls, owner: object, severity: object) -> SlaMetadata:
        return cls(
            (owner.strip() or None) if isinstance(owner, str) else None,
            cast(Severity, severity)
            if isinstance(severity, str) and severity in _SEVERITIES
            else None,
        )


@dataclass(frozen=True, slots=True)
class ImpactNode:
    node: Node
    owner: str | None
    sla_severity: Severity | None


@dataclass(frozen=True, slots=True)
class BlastRadius:
    version: int
    root: str
    nodes: tuple[ImpactNode, ...]
    owners: tuple[str, ...]
    max_sla_severity: Severity | None


class LineageQueries:
    """Traverse dependencies independently at relation and column granularity."""

    def __init__(self, snapshot: LineageGraph) -> None:
        self.version = snapshot.version
        self._graph = snapshot.to_networkx()

    def graph(
        self,
        root: str | None = None,
        depth: int | None = None,
        level: LineageLevel = "table",
    ) -> GraphSlice:
        """Return ancestors and descendants of a root, or the full graph."""
        if root is None:
            if depth is not None:
                raise InvalidInputError("lineage graph depth requires a root")
            return self._slice(set(self._level_graph("table") if level == "table" else self._graph))

        node = self._node(root)
        if level == "table" and node.kind == "column":
            raise InvalidInputError("a column root requires level=column")
        scoped = self._level_graph("column" if node.kind == "column" else "table")
        selected = self._reachable(scoped, root, depth) | self._reachable(
            scoped.reverse(copy=False), root, depth
        )
        if node.kind == "column":
            selected |= {
                parent
                for member in selected
                if (parent := self._parent_id(member)) is not None and parent in self._graph
            }
        elif level == "column":
            selected |= {member for member in self._graph if self._parent_id(member) in selected}
        return self._slice(selected)

    def upstream(self, node: str, depth: int | None = None) -> GraphSlice:
        """Return the root and its upstream dependencies within the hop limit."""
        scoped = self._traversal_graph(node)
        return self._slice(self._reachable(scoped.reverse(copy=False), node, depth))

    def downstream(self, node: str, depth: int | None = None) -> GraphSlice:
        """Return the root and its downstream consumers within the hop limit."""
        return self._slice(self._reachable(self._traversal_graph(node), node, depth))

    def path(self, a: str, b: str) -> tuple[str, ...]:
        """Return a shortest directed path, or an empty tuple if no path exists."""
        scoped = self._traversal_graph(a)
        self._node(b)
        if b not in scoped:
            return ()
        try:
            return tuple(nx.bidirectional_shortest_path(scoped, a, b))
        except nx.NetworkXNoPath:
            return ()

    def blast_radius(
        self,
        node: str,
        *,
        load_catalog: Callable[[set[str]], Mapping[str, SlaMetadata]] | None = None,
    ) -> BlastRadius:
        """Return downstream impact, using live catalog metadata when supplied."""
        descendants = self._reachable(self._traversal_graph(node), node, None) - {node}
        nodes = tuple(self._node(member) for member in sorted(descendants))
        relations = {member.parent_node_id or member.node_id for member in nodes}
        catalog: Mapping[str, SlaMetadata] = (
            load_catalog(relations) if load_catalog is not None and relations else {}
        )
        impacted: list[ImpactNode] = []
        for member in nodes:
            relation_id = member.parent_node_id or member.node_id
            manifest = member.attributes
            if member.parent_node_id is not None and relation_id in self._graph:
                parent_attributes = cast(
                    Mapping[str, object], self._graph.nodes[relation_id]["attributes"]
                )
                manifest = {**parent_attributes, **manifest}
            fallback = SlaMetadata.from_values(manifest.get("owner"), manifest.get("sla_severity"))
            current = catalog.get(relation_id, fallback)
            impacted.append(
                ImpactNode(
                    member, current.owner or fallback.owner, current.severity or fallback.severity
                )
            )
        owners = sorted({impact.owner for impact in impacted if impact.owner is not None})
        severities: Iterator[Severity] = (
            impact.sla_severity for impact in impacted if impact.sla_severity is not None
        )
        return BlastRadius(
            self.version,
            node,
            tuple(impacted),
            tuple(owners),
            max(severities, key=_SEVERITIES.index, default=None),
        )

    def _node(self, node_id: str) -> Node:
        if node_id not in self._graph:
            raise NotFoundError("lineage node not found", context={"node_id": node_id})
        data = self._graph.nodes[node_id]
        return Node(
            node_id,
            cast(UUID | None, data["dataset_id"]),
            deepcopy(cast(Mapping[str, object], data["attributes"])),
        )

    def _level_graph(self, level: LineageLevel) -> nx.MultiDiGraph[str]:
        return nx.subgraph_view(
            self._graph,
            filter_node=lambda node: (self._parent_id(node) is not None) == (level == "column"),
        )

    def _parent_id(self, node_id: str) -> str | None:
        return cast(str | None, self._graph.nodes[node_id]["parent_node_id"])

    def _traversal_graph(self, root: str) -> nx.MultiDiGraph[str]:
        return self._level_graph("column" if self._node(root).kind == "column" else "table")

    @staticmethod
    def _reachable(graph: nx.MultiDiGraph[str], root: str, depth: int | None) -> set[str]:
        if depth is not None and depth < 0:
            raise InvalidInputError("lineage depth must be nonnegative")
        return set(nx.single_source_shortest_path_length(graph, root, cutoff=depth))

    def _slice(self, selected: Set[str]) -> GraphSlice:
        edges = self._graph.subgraph(selected).edges(keys=True)
        return GraphSlice(
            self.version,
            tuple(self._node(node) for node in sorted(selected)),
            tuple(Edge(a, b, cast(LineageOrigin, origin)) for a, b, origin in sorted(edges)),
        )
