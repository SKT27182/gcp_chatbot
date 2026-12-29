"""Factory for embedding clients."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.embeddings.base import EmbeddingClient
from app.providers.embeddings.litellm import LiteLLMEmbeddingClient
from app.providers.embeddings.memory import MemoryEmbeddingClient
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_embedding_client(settings: Settings) -> EmbeddingClient:
    if use_memory_adapters(settings) or not settings.documents_enabled:
        logger.info("Using MemoryEmbeddingClient")
        return MemoryEmbeddingClient(dimensions=settings.embedding_dimensions)
    require_cloud_settings(
        settings,
        feature="EmbeddingClient",
        gcp_project_id=settings.gcp_project_id,
    )
    logger.info("Using LiteLLMEmbeddingClient model=%s", settings.embedding_model)
    return LiteLLMEmbeddingClient(settings)
