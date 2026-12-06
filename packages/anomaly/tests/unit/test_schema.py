from dataclasses import asdict

import pytest

from datapulse_anomaly.detectors.schema import detect_schema_change
from datapulse_core.interfaces import ColumnSchema
from datapulse_profiling.schema_diff import diff_schema

pytestmark = pytest.mark.unit

ORDER_ID = ColumnSchema("order_id", "BIGINT", False, 1)


@pytest.mark.parametrize(
    ("before", "after", "kind"),
    [
        ([], [ORDER_ID], "added"),
        ([ORDER_ID], [], "removed"),
        ([ORDER_ID], [ColumnSchema("order_id", "VARCHAR", False, 1)], "type_changed"),
        ([ORDER_ID], [ColumnSchema("sale_id", "BIGINT", False, 1)], "probable_rename"),
    ],
)
def test_any_recorded_schema_change_is_detected(
    before: list[ColumnSchema], after: list[ColumnSchema], kind: str
) -> None:
    changes = [asdict(change) for change in diff_schema(before, after)]
    assert changes[0]["kind"] == kind

    detection = detect_schema_change(
        {"schema_baseline_run_id": "previous-run", "schema_diff": changes}
    )

    assert detection is not None
    assert detection.kind == "schema_change"
    assert detection.column_name is None
    assert detection.score == detection.threshold == 1.0
    assert detection.reference_window == {"baseline_run_id": "previous-run", "changes": changes}


@pytest.mark.parametrize("details", [{}, {"schema_diff": []}, {"schema_diff": None}])
def test_absent_or_unchanged_schema_produces_no_detection(details: dict[str, object]) -> None:
    assert detect_schema_change(details) is None
