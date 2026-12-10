"""Resolve sensitive catalog columns and their downstream lineage."""

from collections import defaultdict
from collections.abc import Mapping, Set

from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Dataset, DatasetColumn, LineageNode
from datapulse_core.errors import NotFoundError
from datapulse_lineage.queries import LineageQueries
from datapulse_lineage.repository import LineageGraphCache


def masked_columns(
    session: Session, lineage: LineageGraphCache, defaults: Mapping[str, Set[str]]
) -> dict[str, set[str]]:
    """Apply catalog tags, pipeline annotations, and confirmed column dependencies."""
    labels: dict[str, set[str]] = defaultdict(set)
    for dataset, names in defaults.items():
        labels[dataset].update(names)
    for dataset, name in session.execute(
        select(Dataset.node_id, DatasetColumn.name)
        .join(DatasetColumn, DatasetColumn.dataset_id == Dataset.id)
        .where(DatasetColumn.is_pii.is_(True))
    ):
        labels[dataset.lower()].add(name.lower())
    direct = {f"{dataset}.{name}" for dataset, names in labels.items() for name in names}
    annotated = session.scalars(
        select(LineageNode.node_id).where(
            LineageNode.kind == "column", LineageNode.attributes["is_pii"].as_boolean().is_(True)
        )
    )
    seeds = direct.union(annotated)
    if not seeds:
        return labels

    queries = LineageQueries(lineage.get())
    for seed in seeds:
        dataset, _, column = seed.rpartition(".")
        labels[dataset].add(column)
        try:
            descendants = queries.downstream(seed)
        except NotFoundError:
            # Catalog labels can be present before a model's column lineage has been imported.
            continue
        for node in descendants.nodes:
            if node.parent_node_id is not None:
                labels[node.parent_node_id].add(node.node_id.rpartition(".")[2])
    return labels
