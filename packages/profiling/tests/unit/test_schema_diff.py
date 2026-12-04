import pytest

from datapulse_core.interfaces import ColumnSchema
from datapulse_profiling.schema_diff import SchemaChange, diff_schema

pytestmark = pytest.mark.unit


def test_schema_diff_reports_column_changes_in_ordinal_order() -> None:
    amount = ColumnSchema("amount", "DECIMAL(18,2)", False, 1)
    total = ColumnSchema("total", "DECIMAL(18,2)", False, 1)
    units = ColumnSchema("units", "INTEGER", False, 2)
    wider_units = ColumnSchema("units", "BIGINT", False, 2)
    obsolete = ColumnSchema("obsolete", "BOOLEAN", True, 3)
    discount = ColumnSchema("discount", "DOUBLE", True, 3)
    country = ColumnSchema("country", "VARCHAR", True, 4)

    assert diff_schema([obsolete, amount, units], [country, wider_units, total, discount]) == [
        SchemaChange("probable_rename", amount, total),
        SchemaChange("type_changed", units, wider_units),
        SchemaChange("removed", obsolete, None),
        SchemaChange("added", None, discount),
        SchemaChange("added", None, country),
    ]


def test_columns_of_the_same_type_in_different_positions_are_not_paired() -> None:
    previous = ColumnSchema("country", "VARCHAR", True, 1)
    current = ColumnSchema("region", "VARCHAR", True, 2)

    assert diff_schema([previous], [current]) == [
        SchemaChange("removed", previous, None),
        SchemaChange("added", None, current),
    ]


def test_reordering_and_nullability_do_not_change_a_names_and_types_diff() -> None:
    before = [ColumnSchema("country", "VARCHAR", True, 1), ColumnSchema("id", "INTEGER", False, 2)]
    after = [ColumnSchema("id", "INTEGER", False, 1), ColumnSchema("country", "VARCHAR", False, 2)]

    assert not diff_schema(before, after)
