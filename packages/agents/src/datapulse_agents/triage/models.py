"""Validated triage decisions and the evidence presented to the model."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from datapulse_core.models import Severity


class TriageDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    severity: Severity
    decision: Literal["investigate", "dismiss", "merge"]
    merge_into: UUID | None = None
    justification: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

    @model_validator(mode="after")
    def _require_merge_target(self) -> Self:
        if (self.decision == "merge") != (self.merge_into is not None):
            raise ValueError("merge_into must be provided exactly when the decision is merge")
        return self


class IncidentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    severity: Severity
    candidate_root_node: str | None = None


class TriageSignal(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source: Literal["anomaly", "check"]
    dataset: str
    signal: str
    severity: Severity
    value: float | None = None


class TriageContext(BaseModel):
    incident: IncidentSummary
    signals: tuple[TriageSignal, ...] = ()
    open_incidents: tuple[IncidentSummary, ...] = ()
