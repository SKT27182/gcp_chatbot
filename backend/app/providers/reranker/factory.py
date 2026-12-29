"""Factory for rerankers."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.reranker.base import Reranker
from app.providers.reranker.identity import IdentityReranker
from app.providers.reranker.vertex import VertexReranker
from app.providers.selection import use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_reranker(settings: Settings) -> Reranker:
    if use_memory_adapters(settings) or not settings.documents_enabled:
        return IdentityReranker()
    logger.info("Using VertexReranker (identity until ranker is configured)")
    return VertexReranker(settings)
