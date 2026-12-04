"""Shared helpers for dataset schemas."""

import hashlib
import json
from collections.abc import Iterable

__all__ = ["schema_hash"]


def schema_hash(columns: Iterable[tuple[str, str]]) -> str:
    """Return a SHA-256 of (name, type) pairs, independent of column order."""
    canonical = json.dumps(sorted(columns), separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
