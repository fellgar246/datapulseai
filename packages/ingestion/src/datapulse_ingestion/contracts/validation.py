"""Validate source rows and collect one contract report per materialization."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import BaseModel, ValidationError

from datapulse_core.interfaces import RecordBatch
from datapulse_ingestion.contracts import ContractPolicy

MAX_SAMPLES = 20


@dataclass(frozen=True, slots=True)
class RejectedRecord:
    row_number: int
    record: Mapping[str, Any]
    errors: list[dict[str, Any]]


@dataclass(slots=True)
class ContractReport:
    model: type[BaseModel]
    policy: ContractPolicy
    run_id: str
    invalid_rows: int = 0
    samples: list[Any] = field(default_factory=list[Any])

    def validate(self, batch: RecordBatch) -> tuple[RecordBatch, list[RejectedRecord]]:
        """Keep source values intact and return rows to quarantine when configured."""
        kept: list[Mapping[str, Any]] = []
        rejected: list[RejectedRecord] = []
        for row_number, row in enumerate(batch.records, 1):
            try:
                self.model.model_validate(row)
            except ValidationError as exc:
                errors = [
                    {"field": ".".join(map(str, error["loc"])), "code": error["type"]}
                    for error in exc.errors(include_input=False, include_context=False)
                ]
                self.invalid_rows += 1
                if len(self.samples) < MAX_SAMPLES:
                    self.samples.append(
                        {"batch_id": batch.batch_id, "row_number": row_number, "errors": errors}
                    )
                if self.policy == "quarantine":
                    rejected.append(RejectedRecord(row_number, row, errors))
                    continue
            kept.append(row)
        return replace(batch, records=kept), rejected
