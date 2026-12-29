"""Factory for document metadata stores."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.document_store.base import DocumentStore
from app.providers.document_store.firestore import FirestoreDocumentStore
from app.providers.document_store.memory import MemoryDocumentStore
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_document_store(settings: Settings) -> DocumentStore:
    if use_memory_adapters(settings) or not settings.documents_enabled:
        logger.info("Using MemoryDocumentStore")
        return MemoryDocumentStore()
    require_cloud_settings(
        settings,
        feature="DocumentStore",
        gcp_project_id=settings.gcp_project_id,
    )
    logger.info("Using FirestoreDocumentStore")
    return FirestoreDocumentStore(settings)
