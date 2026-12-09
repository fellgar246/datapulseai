# datapulse-lineage

Store table and column dependencies in PostgreSQL and load them into a directed NetworkX graph.

`Node` accepts lower-case identifiers in the form `layer.name` or `layer.name.column`. Layers are `source`, `raw`, `staging` and `marts`. The ID determines the node kind and, for columns, the parent ID. Persist the parent before its columns. A node can link to a catalog dataset and carry JSON attributes such as its owner and description.

`LineageRepository.upsert_node()` keeps the node's UUID and merges supplied top-level attributes. A supplied dataset ID updates the catalog link. Omitting it preserves an existing link. `add_edge()` records an upstream-to-downstream dependency with origin `dbt`, `openlineage` or `sqlglot`. Repeating the same origin is idempotent. Different origins on the same dependency are stored as separate edges.

```python
from datapulse_core.db.session import session_scope
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.repository import LineageGraphCache, LineageRepository

with session_scope(pipeline_sessions) as session:
    repository = LineageRepository(session)
    repository.upsert_node(Node("raw.orders"))
    repository.upsert_node(Node("staging.stg_orders", attributes={"owner": "commerce"}))
    repository.add_edge(Edge("raw.orders", "staging.stg_orders", "dbt"))

cache = LineageGraphCache(reader_sessions)
snapshot = cache.get()
graph = snapshot.to_networkx()
```

Share one cache per process and database. Each read checks a single PostgreSQL row and reuses the snapshot while its version matches. PostgreSQL advances the version within each transaction that changes the graph, including direct writes and cascades. A reload reads the version, nodes and edges from the same database snapshot. `to_networkx()` returns an independent `MultiDiGraph` keyed by node ID, with edge keys and an `origin` attribute that identify each source of evidence.
