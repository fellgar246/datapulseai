"""Embedding provider implementations and settings-driven selector."""

from datapulse_core.errors import ConfigurationError
from datapulse_core.interfaces import EmbeddingProvider
from datapulse_core.settings import Settings
from datapulse_rag.embeddings.hash import HashEmbeddingProvider
from datapulse_rag.embeddings.local import DEFAULT_LOCAL_MODEL, LocalEmbeddingProvider

__all__ = [
    "DEFAULT_LOCAL_MODEL",
    "HashEmbeddingProvider",
    "LocalEmbeddingProvider",
    "build_embedding_provider",
]


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Build the configured `EmbeddingProvider` without requiring API keys for local mode."""
    provider = settings.embeddings_provider
    if provider == "local":
        return LocalEmbeddingProvider()
    if provider == "hash":
        return HashEmbeddingProvider()
    raise ConfigurationError(
        f"embeddings provider {provider!r} is not configured in this environment",
        context={"embeddings_provider": provider},
    )
