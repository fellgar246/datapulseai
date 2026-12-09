"""PostgreSQL persistence and version-aware lineage caching."""

from collections.abc import Mapping, Set
from threading import Lock
from typing import cast
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from datapulse_core.db.tables import LineageEdge, LineageGraphVersion, LineageNode
from datapulse_core.errors import NotFoundError
from datapulse_core.models import LineageOrigin
from datapulse_lineage.graph import Edge, LineageGraph, Node

__all__ = ["LineageGraphCache", "LineageRepository"]


class LineageRepository:
    """Write lineage with the caller's session and transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def upsert_node(self, node: Node) -> UUID:
        """Merge supplied attributes and keep the UUID of an existing node."""
        parent = node.parent_node_id
        statement = insert(LineageNode).values(
            node_id=node.node_id,
            kind=node.kind,
            layer=node.layer,
            parent_id=self._node_key(parent) if parent is not None else None,
            dataset_id=node.dataset_id,
            attributes=dict(node.attributes),
        )
        excluded = statement.excluded
        attributes = LineageNode.attributes.op("||")(excluded.attributes)
        dataset = func.coalesce(excluded.dataset_id, LineageNode.dataset_id)
        key = self._session.scalar(
            statement.on_conflict_do_update(
                index_elements=[LineageNode.node_id],
                set_={
                    "parent_id": excluded.parent_id,
                    "dataset_id": dataset,
                    "attributes": attributes,
                    "updated_at": func.now(),
                },
                where=(
                    LineageNode.parent_id.is_distinct_from(excluded.parent_id)
                    | LineageNode.dataset_id.is_distinct_from(dataset)
                    | LineageNode.attributes.is_distinct_from(attributes)
                ),
            ).returning(LineageNode.id)
        )
        return key if key is not None else self._node_key(node.node_id)

    def add_edge(self, edge: Edge) -> bool:
        """Record an origin for the dependency and return whether it was new."""
        keys = self._node_keys(edge.upstream, edge.downstream)
        statement = (
            insert(LineageEdge)
            .values(
                upstream_id=keys[edge.upstream],
                downstream_id=keys[edge.downstream],
                origin=edge.origin,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    LineageEdge.upstream_id,
                    LineageEdge.downstream_id,
                    LineageEdge.origin,
                ]
            )
            .returning(LineageEdge.id)
        )
        return self._session.scalar(statement) is not None

    def sync_incoming_edges(
        self, origin: LineageOrigin, incoming: Mapping[UUID, Set[UUID]]
    ) -> None:
        """Sync one origin for the supplied targets after upserting nodes in this transaction."""
        desired = {
            (upstream, downstream)
            for downstream, upstreams in incoming.items()
            for upstream in upstreams
        }
        current = {
            (upstream, downstream): key
            for upstream, downstream, key in self._session.execute(
                select(LineageEdge.upstream_id, LineageEdge.downstream_id, LineageEdge.id).where(
                    LineageEdge.origin == origin, LineageEdge.downstream_id.in_(incoming)
                )
            )
        }
        obsolete = current.keys() - desired
        if obsolete:
            self._session.execute(
                delete(LineageEdge).where(LineageEdge.id.in_([current[edge] for edge in obsolete]))
            )
        additions = desired - current.keys()
        if additions:
            self._session.execute(
                insert(LineageEdge).values(
                    [
                        {"upstream_id": upstream, "downstream_id": downstream, "origin": origin}
                        for upstream, downstream in sorted(additions)
                    ]
                )
            )

    def _node_key(self, node_id: str) -> UUID:
        return self._node_keys(node_id)[node_id]

    def _node_keys(self, *node_ids: str) -> dict[str, UUID]:
        keys: dict[str, UUID] = {}
        for node_id, key in self._session.execute(
            select(LineageNode.node_id, LineageNode.id).where(LineageNode.node_id.in_(node_ids))
        ):
            keys[node_id] = key
        for node_id in node_ids:
            if node_id not in keys:
                raise NotFoundError("lineage node not found", context={"node_id": node_id})
        return keys


class LineageGraphCache:
    """Share one cache per process and database across graph readers."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions
        self._lock = Lock()
        self._snapshot: LineageGraph | None = None

    def get(self) -> LineageGraph:
        """Check the committed version and reload from a consistent database snapshot."""
        with self._lock, self._sessions() as session:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            version = session.execute(select(LineageGraphVersion.version)).scalar_one()
            if self._snapshot is None or self._snapshot.version != version:
                self._snapshot = _load_graph(session, version)
            return self._snapshot


def _load_graph(session: Session, version: int) -> LineageGraph:
    nodes = session.execute(
        select(
            LineageNode.id, LineageNode.node_id, LineageNode.dataset_id, LineageNode.attributes
        ).order_by(LineageNode.node_id)
    ).all()
    names = {key: node_id for key, node_id, _, _ in nodes}
    edges = session.execute(
        select(LineageEdge.upstream_id, LineageEdge.downstream_id, LineageEdge.origin).order_by(
            LineageEdge.upstream_id, LineageEdge.downstream_id, LineageEdge.origin
        )
    )
    return LineageGraph(
        version,
        (Node(node_id, dataset_id, attributes) for _, node_id, dataset_id, attributes in nodes),
        (
            Edge(names[upstream], names[downstream], cast(LineageOrigin, origin))
            for upstream, downstream, origin in edges
        ),
    )
