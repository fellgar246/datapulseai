"""Deterministic hash-based embedding provider for fast, repeatable tests."""

import hashlib
import math
import re
from collections.abc import Sequence

from datapulse_core.db.tables import EMBEDDING_DIM

__all__ = ["HashEmbeddingProvider"]

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class HashEmbeddingProvider:
    """Deterministic `EmbeddingProvider` backed by SHA-256 feature hashing.

    Produces unit-normalized vectors of length `dim` with no external dependencies,
    no network calls, and identical outputs across processes and platforms.
    """

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        if dim <= 0:
            raise ValueError("embedding dimension must be positive")
        self.dim = dim

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one deterministic unit vector of length `dim` per input text."""
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = _TOKEN_RE.findall(text.lower())
        features = tokens if tokens else [text.strip().lower() or "__empty__"]
        for feature in features:
            digest = hashlib.sha256(feature.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[bucket] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            # Degenerate cancellation: fall back to hashing the full text directly.
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vec[int.from_bytes(digest[:4], "big") % self.dim] = 1.0
            return vec
        return [v / norm for v in vec]
