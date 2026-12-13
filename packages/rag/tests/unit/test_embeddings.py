"""Unit tests for HashEmbeddingProvider, LocalEmbeddingProvider, and selector."""

import math
from types import SimpleNamespace
from typing import cast

import pytest

from datapulse_core.db.tables import EMBEDDING_DIM
from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import EmbeddingProvider
from datapulse_core.settings import Settings
from datapulse_rag.embeddings import (
    HashEmbeddingProvider,
    LocalEmbeddingProvider,
    build_embedding_provider,
)

pytestmark = pytest.mark.unit


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_hash_embedding_provider_is_deterministic_and_unit_normalized() -> None:
    provider = HashEmbeddingProvider()
    assert isinstance(provider, EmbeddingProvider)
    assert provider.dim == EMBEDDING_DIM

    first = provider.embed(["schema drift in raw.orders", "late payments freshness"])
    second = provider.embed(["schema drift in raw.orders", "late payments freshness"])
    assert first == second
    assert len(first) == 2
    assert len(first[0]) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in first[0])), 1.0, rel_tol=1e-6)
    assert first[0] != first[1]

    # Empty / punctuation-only text still returns a valid unit vector.
    edge = provider.embed(["", "   !!!"])
    assert len(edge[0]) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in edge[0])), 1.0, rel_tol=1e-6)


def test_local_embedding_provider_works_without_keys_and_preserves_lexical_similarity() -> None:
    provider = LocalEmbeddingProvider()
    assert isinstance(provider, EmbeddingProvider)
    assert provider.dim == EMBEDDING_DIM
    assert provider.embed([]) == []

    vectors = provider.embed(
        [
            "amount column renamed to amount_cents causing schema drift",
            "schema drift when amount_cents replaces amount in orders",
            "payment gateway freshness lag delayed settlement",
        ]
    )
    assert len(vectors) == 3
    for vec in vectors:
        assert len(vec) == EMBEDDING_DIM
        assert math.isclose(math.sqrt(sum(x * x for x in vec)), 1.0, rel_tol=1e-6)

    sim_related = _cosine(vectors[0], vectors[1])
    sim_unrelated = _cosine(vectors[0], vectors[2])
    assert sim_related > sim_unrelated + 0.15


def test_build_embedding_provider_selects_configured_backend() -> None:
    local_settings = cast(Settings, SimpleNamespace(embeddings_provider="local"))
    assert isinstance(build_embedding_provider(local_settings), LocalEmbeddingProvider)

    hash_settings = cast(Settings, SimpleNamespace(embeddings_provider="hash"))
    assert isinstance(build_embedding_provider(hash_settings), HashEmbeddingProvider)

    bedrock_settings = cast(Settings, SimpleNamespace(embeddings_provider="bedrock"))
    with pytest.raises(ConfigurationError, match="not configured"):
        build_embedding_provider(bedrock_settings)

    with pytest.raises(ValueError, match="positive"):
        HashEmbeddingProvider(dim=0)
    with pytest.raises(ValueError, match="positive"):
        LocalEmbeddingProvider(dim=-1)
