"""Compare two observations of a dataset's schema."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from datapulse_core.interfaces import ColumnSchema

type ChangeKind = Literal["added", "removed", "type_changed", "probable_rename"]


@dataclass(frozen=True, slots=True)
class SchemaChange:
    kind: ChangeKind
    before: ColumnSchema | None
    after: ColumnSchema | None


def diff_schema(
    before: Sequence[ColumnSchema], after: Sequence[ColumnSchema]
) -> list[SchemaChange]:
    """Compare names and types, pairing removed and added columns by type and position."""
    before_names = {column.name for column in before}
    after_by_name = {column.name: column for column in after}
    added = {column.ordinal: column for column in after if column.name not in before_names}
    changes: list[SchemaChange] = []
    for previous in sorted(before, key=lambda column: column.ordinal):
        current = after_by_name.get(previous.name)
        if current is not None:
            if current.data_type != previous.data_type:
                changes.append(SchemaChange("type_changed", previous, current))
            continue

        candidate = added.get(previous.ordinal)
        if candidate is not None and candidate.data_type == previous.data_type:
            changes.append(SchemaChange("probable_rename", previous, candidate))
            del added[previous.ordinal]
        else:
            changes.append(SchemaChange("removed", previous, None))

    changes.extend(SchemaChange("added", None, added[ordinal]) for ordinal in sorted(added))
    return changes
