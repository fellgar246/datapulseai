"""Domain error hierarchy.

Every error raised on purpose by DataPulse code derives from `DataPulseError`. Each
subclass declares a stable, machine-readable `code` and the HTTP `status` the API
should use when it renders the error as `application/problem+json` (RFC 9457).
Codes are part of the public contract: clients and tests match on them, so they
must never change once released.
"""

from collections.abc import Mapping
from typing import ClassVar

__all__ = [
    "ConfigurationError",
    "ConflictError",
    "DataPulseError",
    "DependencyUnavailableError",
    "InvalidInputError",
    "InvalidTransitionError",
    "NotFoundError",
    "PermissionDeniedError",
    "QueryTimeoutError",
    "WarehouseError",
]


class DataPulseError(Exception):
    """Base class for all expected DataPulse errors.

    Args:
        message: Human-readable description of what went wrong.
        context: Structured, non-sensitive details that help diagnose the error
            (for example the ID of the missing resource). It is copied on creation.
    """

    code: ClassVar[str] = "internal_error"
    status: ClassVar[int] = 500

    def __init__(self, message: str, *, context: Mapping[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.context: dict[str, object] = dict(context or {})

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"


class ConfigurationError(DataPulseError):
    """The runtime configuration is missing or invalid."""

    code = "configuration_invalid"
    status = 500


class InvalidInputError(DataPulseError):
    """A request or document does not satisfy its schema or business rules."""

    code = "invalid_input"
    status = 422


class NotFoundError(DataPulseError):
    """The requested resource does not exist."""

    code = "not_found"
    status = 404


class ConflictError(DataPulseError):
    """The operation conflicts with the current state of a resource."""

    code = "conflict"
    status = 409


class InvalidTransitionError(ConflictError):
    """An incident cannot make the requested state transition."""

    code = "invalid_transition"


class PermissionDeniedError(DataPulseError):
    """The caller is authenticated but not allowed to perform the operation."""

    code = "permission_denied"
    status = 403


class DependencyUnavailableError(DataPulseError):
    """A required service (database, queue, warehouse, LLM provider) cannot be reached."""

    code = "dependency_unavailable"
    status = 503


class WarehouseError(DataPulseError):
    """The warehouse rejected or failed to run a statement."""

    code = "warehouse_error"
    status = 502


class QueryTimeoutError(WarehouseError):
    """A warehouse query was cancelled because it exceeded its time limit."""

    code = "query_timeout"
    status = 504
