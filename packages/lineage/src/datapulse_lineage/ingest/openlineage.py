"""OpenLineage run events for raw ingestion and their lineage projection."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AnyUrl,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_core.db.tables import Dataset
from datapulse_core.errors import InvalidInputError
from datapulse_lineage.graph import Edge, Node
from datapulse_lineage.repository import LineageRepository

__all__ = ["RUN_EVENT_SCHEMA", "RunEvent", "import_run_event"]

RUN_EVENT_SCHEMA = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Facet(BaseModel):
    model_config = ConfigDict(extra="allow")

    producer: AnyUrl = Field(alias="_producer")
    schema_url: AnyUrl = Field(alias="_schemaURL")


class _Run(BaseModel):
    run_id: UUID = Field(alias="runId")
    facets: dict[str, _Facet] = Field(default_factory=dict[str, _Facet])


class _NamedEntity(BaseModel):
    namespace: _Name
    name: _Name
    facets: dict[str, _Facet] = Field(default_factory=dict[str, _Facet])


class _Dataset(_NamedEntity):
    input_facets: dict[str, _Facet] = Field(default_factory=dict[str, _Facet], alias="inputFacets")
    output_facets: dict[str, _Facet] = Field(
        default_factory=dict[str, _Facet], alias="outputFacets"
    )


class RunEvent(BaseModel):
    """The OpenLineage lifecycle emitted by raw ingestion assets."""

    event_type: Literal["START", "COMPLETE", "FAIL"] = Field(alias="eventType")
    event_time: AwareDatetime = Field(alias="eventTime")
    producer: AnyUrl
    schema_url: AnyUrl = Field(alias="schemaURL")
    run: _Run
    job: _NamedEntity
    inputs: list[_Dataset] = Field(default_factory=list[_Dataset])
    outputs: list[_Dataset] = Field(default_factory=list[_Dataset])

    @field_validator("event_time", mode="before")
    @classmethod
    def _check_event_time(cls, value: object) -> datetime:
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                pass
        raise ValueError("eventTime must be an ISO 8601 date-time")


def import_run_event(session: Session, event: RunEvent) -> None:
    """Apply the dependencies declared in this event in the caller's transaction."""
    upstreams = sorted({_relation_id(item.name, output=False) for item in event.inputs})
    downstreams = sorted({_relation_id(item.name, output=True) for item in event.outputs})
    nodes = [Node(node_id) for node_id in (*upstreams, *downstreams)]
    if not nodes:
        return

    dataset_ids = {
        row.node_id: row.id
        for row in session.execute(
            select(Dataset.node_id, Dataset.id).where(
                Dataset.node_id.in_([node.node_id for node in nodes])
            )
        )
    }
    repository = LineageRepository(session)
    for node in nodes:
        repository.upsert_node(Node(node.node_id, dataset_id=dataset_ids.get(node.node_id)))
    for upstream in upstreams:
        for downstream in downstreams:
            repository.add_edge(Edge(upstream, downstream, "openlineage"))


def _relation_id(name: str, *, output: bool) -> str:
    parts = name.split(".")
    if not all(parts) or (output and parts[-2:-1] != ["raw"]):
        raise InvalidInputError(
            "OpenLineage outputs must end in raw.<table>"
            if output
            else "OpenLineage inputs must name a source relation"
        )
    return f"{'raw' if output else 'source'}.{parts[-1]}"
