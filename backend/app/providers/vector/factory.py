"""Factory for vector stores / router."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.providers.vector.firestore import FirestoreVectorStore
from app.providers.vector.memory import MemoryVectorStore
from app.providers.vector.router import VectorStoreRouter
from app.providers.vector.vertex import VertexVectorStore
from app.schema import VectorBackend
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_vector_router(settings: Settings) -> VectorStoreRouter:
    stores: dict[VectorBackend, object] = {}
    if use_memory_adapters(settings) or not settings.documents_enabled:
        stores["firestore"] = MemoryVectorStore(backend="firestore")
        logger.info("Using MemoryVectorStore for firestore")
        return VectorStoreRouter(stores)  # type: ignore[arg-type]
    require_cloud_settings(
        settings,
        feature="VectorStore",
        gcp_project_id=settings.gcp_project_id,
    )
    stores["firestore"] = FirestoreVectorStore(settings)
    logger.info("Using FirestoreVectorStore")
    if settings.vertex_vector_configured:
        stores["vertex"] = VertexVectorStore(settings)
        logger.info("Vertex Vector Search adapter enabled")
    return VectorStoreRouter(stores)  # type: ignore[arg-type]
