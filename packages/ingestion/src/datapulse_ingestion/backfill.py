"""Re-extraction and replacement of one raw partition."""

from collections.abc import Mapping
from datetime import date

from datapulse_core.errors import InvalidInputError
from datapulse_core.ids import new_id
from datapulse_core.interfaces import Source
from datapulse_ingestion.sources import CsvSource, PostgresSource
from datapulse_ingestion.writer import RawWriter

__all__ = ["Backfiller"]

_DATASETS_WITHOUT_COUNTRY = frozenset({"payments", "products"})


class Backfiller:
    """Backfills a dataset using its configured source connector."""

    def __init__(self, writer: RawWriter, sources: Mapping[str, Source]) -> None:
        self._writer = writer
        self._sources = sources

    def backfill(self, dataset: str, date: date, country: str | None = None) -> int:
        """Reload one creation-date partition and return the count inserted."""
        if country is not None and dataset.lower() in _DATASETS_WITHOUT_COUNTRY:
            raise InvalidInputError(
                f"dataset {dataset!r} does not have a country column", context={"dataset": dataset}
            )
        source = self._sources.get(dataset)
        if source is None:
            raise InvalidInputError(f"unknown dataset {dataset!r}", context={"dataset": dataset})
        batch_id = f"backfill-{new_id()}"
        if isinstance(source, PostgresSource):
            batches = source.extract_partition(date, batch_id, country=country)
        elif isinstance(source, CsvSource):
            batches = source.extract_all(batch_id)
        else:
            batches = source.extract(None, batch_id)
        return self._writer.replace_partition(dataset, date, batches, country=country)
