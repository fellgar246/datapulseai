"""Local, key-free embedding provider with optional sentence-transformers backend."""

import hashlib
import importlib
import itertools
import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from datapulse_core.db.tables import EMBEDDING_DIM

__all__ = ["DEFAULT_LOCAL_MODEL", "LocalEmbeddingProvider"]

DEFAULT_LOCAL_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class LocalEmbeddingProvider:
    """Key-free local `EmbeddingProvider` (REQ-RAG-005).

    When `use_sentence_transformers=True` and `sentence-transformers` is installed,
    uses the configured local transformer model lazily. Otherwise uses a built-in
    zero-key multi-scale n-gram feature-hashing encoder (word unigrams, bigrams,
    and character 3-5-grams projected into L2-normalized `dim`-dimensional vectors).
    """

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_LOCAL_MODEL,
        dim: int = EMBEDDING_DIM,
        use_sentence_transformers: bool = False,
    ) -> None:
        if dim <= 0:
            raise ValueError("embedding dimension must be positive")
        self.model_name = model_name
        self.dim = dim
        self._use_sentence_transformers = use_sentence_transformers
        self._model: Any | None = None

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one L2-normalized vector of length `dim` per input text."""
        if not texts:
            return []
        if self._use_sentence_transformers:
            model = self._load_sentence_transformer()
            if model is not None:
                encoded = model.encode(list(texts), normalize_embeddings=True)
                vectors = [[float(x) for x in row] for row in encoded]
                if vectors and len(vectors[0]) != self.dim:
                    raise ValueError(
                        f"model {self.model_name!r} returned dim {len(vectors[0])}, "
                        f"expected {self.dim}"
                    )
                return vectors
        return [self._embed_local_ngram(text) for text in texts]

    def _load_sentence_transformer(self) -> Any | None:
        if self._model is not None:
            return self._model
        try:
            st = importlib.import_module("sentence_transformers")
        except ImportError:
            return None
        self._model = st.SentenceTransformer(self.model_name)
        return self._model

    def _embed_local_ngram(self, text: str) -> list[float]:
        tokens = _TOKEN_RE.findall(text.lower())
        counts: Counter[tuple[str, float]] = Counter()
        if not tokens:
            counts[(f"raw:{text.strip().lower() or '__empty__'}", 1.0)] += 1
        else:
            for tok in tokens:
                counts[(f"w:{tok}", 2.0)] += 1
                if len(tok) >= 3:
                    padded = f"<{tok}>"
                    for n in (3, 4, 5):
                        if len(padded) >= n:
                            for idx in range(len(padded) - n + 1):
                                counts[(f"c{n}:{padded[idx : idx + n]}", 0.5)] += 1
            for first, second in itertools.pairwise(tokens):
                counts[(f"b:{first}_{second}", 1.5)] += 1

        vec = [0.0] * self.dim
        for (feature, base_weight), freq in counts.items():
            weight = base_weight * (1.0 + math.log(freq))
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
            # Two independent hash projections reduce collision noise.
            b1 = int.from_bytes(digest[:4], "big") % self.dim
            s1 = 1.0 if (digest[4] & 1) == 0 else -1.0
            b2 = int.from_bytes(digest[8:12], "big") % self.dim
            s2 = 1.0 if (digest[12] & 1) == 0 else -1.0
            vec[b1] += s1 * weight
            vec[b2] += s2 * weight * 0.5

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            digest = hashlib.blake2b(text.encode("utf-8"), digest_size=8).digest()
            vec[int.from_bytes(digest[:4], "big") % self.dim] = 1.0
            return vec
        return [v / norm for v in vec]
