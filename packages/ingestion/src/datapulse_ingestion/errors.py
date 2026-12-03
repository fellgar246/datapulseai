"""Errors raised by the ingestion connectors."""

from datapulse_core.errors import DataPulseError

__all__ = ["SourceResponseError"]


class SourceResponseError(DataPulseError):
    """A source answered, but not with something the connector can use.

    Raised for client errors (4xx), bodies that are not the expected JSON, and
    pagination that would loop forever. Retrying would not help, unlike when a
    source is unavailable (`DependencyUnavailableError`).
    """

    code = "source_response_invalid"
    status = 502
