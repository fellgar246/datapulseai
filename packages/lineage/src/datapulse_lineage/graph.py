"""Lineage identities and directed graph snapshots."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

import networkx as nx  # pyright: ignore[reportMissingTypeStubs]

from datapulse_core.errors import InvalidInputError
from datapulse_core.models import LINEAGE_NODE_ID_PATTERN, LineageOrigin, literal_values

__all__ = ["Edge", "LineageGraph", "Node"]

_NODE_ID = re.compile(LINEAGE_NODE_ID_PATTERN)


def _validate_id(node_id: str) -> None:
    if _NODE_ID.fullmatch(node_id) is None:
        raise InvalidInputError(
            "lineage node IDs must use layer.name or layer.name.column",
            context={"node_id": node_id},
        )


@dataclass(frozen=True, slots=True)
class Node:
    """A source, table or column identified by its qualified name."""

    node_id: str
    dataset_id: UUID | None = None
    attributes: Mapping[str, object] = field(default_factory=lambda: dict[str, object]())

    def __post_init__(self) -> None:
        _validate_id(self.node_id)

    @property
    def layer(self) -> str:
        return self.node_id.partition(".")[0]

    @property
    def parent_node_id(self) -> str | None:
        return self.node_id.rpartition(".")[0] if self.node_id.count(".") == 2 else None

    @property
    def kind(self) -> Literal["source", "table", "column"]:
        if self.parent_node_id is not None:
            return "column"
        return "source" if self.layer == "source" else "table"


@dataclass(frozen=True, slots=True)
class Edge:
    """Evidence of a dependency from upstream to downstream."""

    upstream: str
    downstream: str
    origin: LineageOrigin

    def __post_init__(self) -> None:
        _validate_id(self.upstream)
        _validate_id(self.downstream)
        if self.upstream == self.downstream:
            raise InvalidInputError("lineage edges cannot link a node to itself")
        if self.origin not in literal_values(LineageOrigin):
            raise InvalidInputError("invalid lineage edge origin", context={"origin": self.origin})


class LineageGraph:
    """A versioned snapshot with one directed edge per source of evidence."""

    def __init__(self, version: int, nodes: Iterable[Node], edges: Iterable[Edge]) -> None:
        self._version = version
        self._graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
        for node in nodes:
            self._graph.add_node(
                node.node_id,
                layer=node.layer,
                kind=node.kind,
                parent_node_id=node.parent_node_id,
                dataset_id=node.dataset_id,
                attributes=deepcopy(dict(node.attributes)),
            )
        for edge in edges:
            self._graph.add_edge(
                edge.upstream, edge.downstream, key=edge.origin, origin=edge.origin
            )

    @property
    def version(self) -> int:
        return self._version

    def to_networkx(self) -> nx.MultiDiGraph[str]:
        """Return a graph callers can change without affecting cached snapshots."""
        return deepcopy(self._graph)
