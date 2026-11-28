"""Tests for custom column types."""

import pytest
from sqlalchemy.dialects import postgresql

from datapulse_core.db.types import Vector

DIALECT = postgresql.dialect()


@pytest.mark.unit
def test_column_spec_includes_dimension() -> None:
    assert Vector(3).get_col_spec() == "vector(3)"


@pytest.mark.unit
def test_rejects_non_positive_dimension() -> None:
    with pytest.raises(ValueError, match="positive"):
        Vector(0)


@pytest.mark.unit
def test_ddl_renders_the_pgvector_type() -> None:
    assert Vector(3).compile(dialect=DIALECT) == "vector(3)"


@pytest.mark.unit
def test_binds_lists_as_pgvector_text() -> None:
    vector = Vector(3)

    assert vector.process_bind_param([1, 0.5, -2], DIALECT) == "[1.0,0.5,-2.0]"
    assert vector.process_bind_param(None, DIALECT) is None


@pytest.mark.unit
def test_bind_rejects_wrong_dimension() -> None:
    with pytest.raises(ValueError, match="dimension 3"):
        Vector(3).process_bind_param([1.0, 2.0], DIALECT)


@pytest.mark.unit
def test_parses_pgvector_text() -> None:
    vector = Vector(3)

    assert vector.process_result_value("[1,0.5,-2]", DIALECT) == [1.0, 0.5, -2.0]
    assert vector.process_result_value("[]", DIALECT) == []
    assert vector.process_result_value(None, DIALECT) is None
