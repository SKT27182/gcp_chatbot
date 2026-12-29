"""Factory for blob stores."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.blob.base import BlobStore
from app.providers.blob.gcs import GcsBlobStore
from app.providers.blob.memory import MemoryBlobStore
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_blob_store(settings: Settings) -> BlobStore:
    if use_memory_adapters(settings) or not settings.documents_enabled:
        logger.info("Using MemoryBlobStore")
        return MemoryBlobStore()
    require_cloud_settings(
        settings,
        feature="BlobStore",
        gcs_documents_bucket=settings.gcs_documents_bucket,
    )
    logger.info("Using GcsBlobStore bucket=%s", settings.gcs_documents_bucket)
    return GcsBlobStore(settings)
