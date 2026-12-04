"""File-based extraction from CSV files dropped in a landing directory.

`CsvSource` reads every `*.csv` file of one directory, in name order (date-named
snapshots are therefore read oldest first), and yields its rows in batches. Once
a file has been read it gets a processed marker and later extractions skip it.
Files whose name starts with a dot are ignored, as writers use such names for
files that are still being written.

A marker records the file's name and the SHA-256 of its content, so a file that
is replaced with different content counts as a new file and is read again, while
an identical copy is not. The default `FileMarkerStore` keeps the markers in a
`.processed` directory next to the files.

A file is marked only after the caller asks for the batch that follows its last
one, that is, after the caller has handled all its rows. A run that fails halfway
through a file leaves it unmarked, and the next run reads the whole file again:
delivery is at least once, so loading must be idempotent by batch ID. Batch IDs
are `<batch_id>-<file stem>-<part>`, so repeating a run gives a file the same IDs
whichever other files were already processed.

Values stay as the text in the file, except that empty fields become `None`, as
do the fields a short row lacks; a long row keeps its surplus fields as a list
under `_extra_fields`. Turning text into numbers or timestamps is the data
contract's job. Each file is a complete export, so `since` does not apply: the
markers alone decide what is new.
"""

import csv
import hashlib
import io
import json
import os
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from datapulse_core.interfaces import RecordBatch
from datapulse_ingestion.sources._common import (
    DEFAULT_BATCH_SIZE,
    Now,
    check_batch_size,
    part_id,
    utc_now,
)

__all__ = ["EXTRA_FIELDS", "MARKERS_DIR", "CsvSource", "FileMarkerStore", "ProcessedMarkers"]

MARKERS_DIR = ".processed"
EXTRA_FIELDS = "_extra_fields"
"""Key under which a row keeps the fields it has beyond the header, as a list."""


@runtime_checkable
class ProcessedMarkers(Protocol):
    """Remembers which files a `CsvSource` has already processed."""

    def is_processed(self, name: str, sha256: str) -> bool:
        """Return whether the file `name` with content hash `sha256` was processed."""
        ...

    def mark_processed(self, name: str, sha256: str, batch_id: str) -> None:
        """Record that the file `name` with content hash `sha256` was processed."""
        ...


class FileMarkerStore:
    """Keeps one small JSON marker file per processed file in `directory`."""

    def __init__(self, directory: str | Path, now: Now = utc_now) -> None:
        self.directory = Path(directory)
        self._now = now

    def is_processed(self, name: str, sha256: str) -> bool:
        return self._path(name, sha256).exists()

    def mark_processed(self, name: str, sha256: str, batch_id: str) -> None:
        target = self._path(name, sha256)
        target.parent.mkdir(parents=True, exist_ok=True)
        marker = {
            "file": name,
            "sha256": sha256,
            "batch_id": batch_id,
            "processed_at": self._now().isoformat(),
        }
        # Write then rename, so a crash never leaves a marker that cannot be read.
        descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(marker, handle)
            Path(temporary).replace(target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _path(self, name: str, sha256: str) -> Path:
        return self.directory / f"{name}.{sha256}.json"


class CsvSource:
    """Extracts the rows of the CSV files in a landing directory, each file once.

    Args:
        directory: Directory the files are dropped in, for example
            `<landing_dir>/products`.
        contract: The model every extracted record must satisfy.
        name: Source name recorded on each batch; defaults to the directory name.
        markers: Where processed markers are kept; defaults to a `FileMarkerStore`
            in `<directory>/.processed`.
        batch_size: Most rows per batch.
        now: Clock for `RecordBatch.extracted_at`.
        stable_batch_ids: Use file name and content to identify batches across incremental runs.
            Keep the batch size fixed when replaying a file with this option.
    """

    def __init__(
        self,
        directory: str | Path,
        *,
        contract: type[BaseModel],
        name: str | None = None,
        markers: ProcessedMarkers | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        now: Now = utc_now,
        stable_batch_ids: bool = False,
    ) -> None:
        self.directory = Path(directory)
        self.name = name or self.directory.name
        self.markers = markers or FileMarkerStore(self.directory / MARKERS_DIR, now=now)
        self.batch_size = check_batch_size(batch_size)
        self._contract = contract
        self._now = now
        self._stable_batch_ids = stable_batch_ids

    def contract(self) -> type[BaseModel]:
        return self._contract

    def pending_files(self) -> list[Path]:
        """Return the files the next extraction would read, in reading order."""
        return [path for path, _, _ in self._files(unprocessed_only=True)]

    def extract(self, since: datetime | None, batch_id: str) -> Iterator[RecordBatch]:
        """Yield the rows of every unprocessed file; `since` is ignored.

        A file without data rows yields nothing but is still marked processed. A
        missing directory means no files have arrived yet.
        """
        del since  # each file is a full export; the markers track what is new
        yield from self._extract(batch_id, unprocessed_only=True)

    def extract_all(self, batch_id: str) -> Iterator[RecordBatch]:
        """Replay all landing files without reading or writing processed markers."""
        yield from self._extract(batch_id, unprocessed_only=False)

    def _extract(self, batch_id: str, *, unprocessed_only: bool) -> Iterator[RecordBatch]:
        for path, content, digest in self._files(unprocessed_only=unprocessed_only):
            rows = _parse(content)
            prefix = digest if unprocessed_only and self._stable_batch_ids else batch_id
            for part, start in enumerate(range(0, len(rows), self.batch_size)):
                yield RecordBatch(
                    source=self.name,
                    batch_id=part_id(prefix, path.stem, part),
                    records=rows[start : start + self.batch_size],
                    extracted_at=self._now(),
                )
            if unprocessed_only:
                self.markers.mark_processed(path.name, digest, batch_id)

    def _files(self, *, unprocessed_only: bool) -> Iterator[tuple[Path, bytes, str]]:
        if not self.directory.is_dir():
            return
        files = sorted(
            p for p in self.directory.glob("*.csv") if p.is_file() and not p.name.startswith(".")
        )
        for path in files:
            content = path.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if not unprocessed_only or not self.markers.is_processed(path.name, digest):
                yield path, content, digest


def _parse(content: bytes) -> list[dict[str, Any]]:
    text = content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""), restkey=EXTRA_FIELDS)
    return [{key: value or None for key, value in row.items()} for row in reader]
