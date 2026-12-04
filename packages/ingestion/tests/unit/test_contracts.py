from datetime import UTC, datetime
from decimal import Decimal

import pytest

from datapulse_core.interfaces import RecordBatch
from datapulse_ingestion.contracts import ProductContract
from datapulse_ingestion.contracts.validation import ContractReport

pytestmark = pytest.mark.unit


def test_lax_contract_parses_csv_without_rewriting_raw_values() -> None:
    loaded_at = datetime(2026, 1, 5, tzinfo=UTC)
    row = {
        "product_id": "1",
        "sku": "US-0001",
        "name": "Notebook",
        "category": "books",
        "price": "12.50",
        "is_active": "true",
        "created_at": loaded_at.isoformat(),
        "updated_at": loaded_at.isoformat(),
    }
    parsed = ProductContract.model_validate(row)
    assert parsed.product_id == 1
    assert parsed.price == Decimal("12.50")
    assert parsed.is_active is True
    assert parsed.created_at == loaded_at

    bad = {**row, "price": "invalid"}
    batch = RecordBatch("products", "batch", [row, *([bad] * 25)], loaded_at)
    warn = ContractReport(ProductContract, "warn", "run-id")
    preserved, rejected = warn.validate(batch)
    assert preserved.records == batch.records
    assert not rejected
    assert warn.invalid_rows == 25
    assert len(warn.samples) == 20
    assert warn.samples[0] == {
        "batch_id": "batch",
        "row_number": 2,
        "errors": [{"field": "price", "code": "decimal_parsing"}],
    }

    quarantine = ContractReport(ProductContract, "quarantine", "run-id")
    kept, rejected = quarantine.validate(batch)
    assert kept.records == [row]
    assert len(rejected) == 25
    assert rejected[0].record == bad
