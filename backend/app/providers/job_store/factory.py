"""Factory for job store implementations based on settings."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.job_store.base import JobStore
from app.providers.job_store.firestore import FirestoreJobStore
from app.providers.job_store.memory import MemoryJobStore
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_job_store(settings: Settings) -> JobStore:
    if use_memory_adapters(settings) or not (
        settings.jobs_enabled or settings.documents_enabled
    ):
        logger.info("Using MemoryJobStore")
        return MemoryJobStore()
    require_cloud_settings(
        settings,
        feature="JobStore",
        gcp_project_id=settings.gcp_project_id,
    )
    logger.info("Using FirestoreJobStore project=%s", settings.gcp_project_id)
    return FirestoreJobStore(settings)
