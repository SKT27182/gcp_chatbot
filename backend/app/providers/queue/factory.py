"""Factory for queue clients based on settings."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.queue.base import QueueClient
from app.providers.queue.memory import MemoryQueueClient
from app.providers.queue.pubsub import PubSubQueueClient
from app.providers.selection import require_cloud_settings, use_memory_adapters
from app.utils.logger import get_logger

logger = get_logger(__name__)


def create_queue_client(settings: Settings, *, topic: str | None = None) -> QueueClient:
    resolved = settings.pubsub_topic if topic is None else topic
    if use_memory_adapters(settings) or not settings.jobs_enabled:
        logger.info("Jobs disabled — using MemoryQueueClient")
        return MemoryQueueClient()
    require_cloud_settings(
        settings,
        feature="QueueClient",
        gcp_project_id=settings.gcp_project_id,
        pubsub_topic=resolved,
    )
    logger.info("Using PubSubQueueClient topic=%s", resolved)
    return PubSubQueueClient(settings, topic=resolved)


def create_document_queue_client(settings: Settings) -> QueueClient:
    if use_memory_adapters(settings) or not settings.documents_enabled:
        logger.info("Documents disabled — using MemoryQueueClient")
        return MemoryQueueClient()
    require_cloud_settings(
        settings,
        feature="DocumentQueue",
        gcp_project_id=settings.gcp_project_id,
        document_pubsub_topic=settings.document_pubsub_topic,
    )
    logger.info("Using PubSubQueueClient topic=%s", settings.document_pubsub_topic)
    return PubSubQueueClient(settings, topic=settings.document_pubsub_topic)
