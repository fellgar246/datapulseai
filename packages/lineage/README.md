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

## Dependency queries

Instantiate `LineageQueries` with `cache.get()` to query a single version of lineage. `upstream(node, depth)` and `downstream(node, depth)` return the root, reachable nodes, and edges with their origins. Set `depth=0` for just the root or omit it for unbounded traversal. `path(a, b)` returns the ordered IDs along a shortest directed path. `blast_radius(node)` returns downstream nodes, owners and the highest configured SLA severity. It accepts an optional batch loader for catalog metadata to supplement the snapshot. [Lineage API](../../apps/api/README.md#lineage-queries)

## dbt manifest

Dagster imports table lineage from `manifest.json` when it registers the ShopFlow catalog. `load_dbt_lineage(path)` reads models, sources, seeds and snapshots and resolves their upstream dependencies. Models use their schema and alias. Sources use their physical identifier and map to the `source` layer when their schema is external to the catalog layers. The importer stores descriptions, `owner`, and supported `sla_severity` values from dbt metadata as node attributes. Resource-level values override source defaults, and `config.meta` takes precedence over top-level `meta`. [dbt manifest](https://docs.getdbt.com/reference/artifacts/manifest-json)

`import_dbt_lineage(session, lineage)` links matching registered datasets and refreshes the incoming `dbt` edges for nodes present in the manifest. Arrows point from dependency to consumer. Edges from other origins and edges into nodes outside the manifest are preserved. Reimporting equivalent metadata and dependencies keeps the cached graph version.

## OpenLineage

`RunEvent` validates the run envelope for raw ingestion. `import_run_event(session, event)` projects the declared inputs and outputs to `source.<table>` and `raw.<table>`. It records the dependency with origin `openlineage` and links catalog datasets by node ID where available. [Receiver and Dagster configuration](../../apps/api/README.md#openlineage-events)

## Column lineage

After dbt finishes writing to DuckDB, Dagster reads the compiled SQL from the successful model entries in `run_results.json`. The importer uses warehouse catalog schemas to qualify input columns and expand wildcards. SQLGlot traces output expressions through aliases, CTEs, subqueries and set operations to their physical input columns. The importer reads catalog metadata and analyzes the SQL as text. [SQLGlot lineage API](https://sqlglot.com/sqlglot/lineage.html)

Column nodes belong to their parent relations and inherit their dataset link when available. A completed analysis refreshes incoming `sqlglot` edges for the current output columns and preserves edges from other origins. Ambiguous or unresolved inputs produce structured warnings while confirmed dependencies are stored. A missing compiled query or model schema skips that model. Expressions such as `count(*)` can produce a column with no incoming column edges.
