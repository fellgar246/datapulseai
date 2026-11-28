"""Custom column types for the metadata store."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, UserDefinedType

__all__ = ["Vector"]


class _PgVector(UserDefinedType[Any]):
    """Renders the pgvector column type in DDL."""

    cache_ok = True

    def __init__(self, dim: int) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return f"vector({self.dim})"


class Vector(TypeDecorator[list[float]]):
    """A pgvector `vector(dim)` column, exposed to Python as `list[float]`.

    Values are sent and received in pgvector's text form (`[0.1,0.2,...]`), so no
    driver-specific adapter is needed.
    """

    impl = _PgVector
    cache_ok = True

    def __init__(self, dim: int) -> None:
        if dim <= 0:
            raise ValueError("vector dimension must be positive")
        super().__init__(dim)
        self.dim = dim

    def process_bind_param(self, value: Sequence[float] | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if len(value) != self.dim:
            raise ValueError(f"expected a vector of dimension {self.dim}, got {len(value)}")
        return "[" + ",".join(repr(float(component)) for component in value) + "]"

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        if value is None:
            return None
        body = str(value).strip().removeprefix("[").removesuffix("]")
        return [float(component) for component in body.split(",")] if body else []
