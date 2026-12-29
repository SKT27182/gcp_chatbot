"""Enqueue document ingest / delete / reindex jobs."""

from __future__ import annotations

from datetime import UTC, datetime

from app.providers.job_store.base import JobStore
from app.providers.queue.base import QueueClient
from app.schema import DocumentError, DocumentJobPayload, JobEnvelope, JobType, VectorBackend
from app.utils.logger import get_logger
from app.utils.request_context import current_request_id

logger = get_logger(__name__)


def ingest_job_id(document_id: str) -> str:
    return f"ingest:{document_id}"


def delete_job_id(document_id: str) -> str:
    return f"delete:{document_id}"


def reindex_job_id(document_id: str, generation: int) -> str:
    return f"reindex:{document_id}:{generation}"


class DocumentJobService:
    def __init__(self, *, queue: QueueClient, jobs: JobStore) -> None:
        self._queue = queue
        self._jobs = jobs

    async def enqueue(
        self,
        *,
        job_type: JobType,
        user_id: str,
        document_id: str,
        vector_backend: VectorBackend = "firestore",
        source_backend: VectorBackend | None = None,
        generation: int = 1,
        job_id: str | None = None,
        operation_id: str | None = None,
    ) -> str:
        job_id = job_id or _job_id_for(job_type, document_id, generation)
        now = datetime.now(UTC)
        try:
            existing = await self._jobs.get_job(user_id=user_id, job_id=job_id)
            if existing is not None and existing.status == "succeeded":
                logger.info("Skip document enqueue job_id=%s status=%s", job_id, existing.status)
                return job_id
            if (
                existing is not None
                and existing.status == "running"
                and existing.lease_expires_at is not None
                and existing.lease_expires_at > now
            ):
                logger.info("Skip document enqueue job_id=%s status=running", job_id)
                return job_id
            if existing is None:
                await self._jobs.create_job(
                    job_id=job_id,
                    job_type=job_type,
                    user_id=user_id,
                    document_id=document_id,
                    created_at=now,
                )
            elif existing.status in ("failed", "running"):
                await self._jobs.requeue_job(user_id=user_id, job_id=job_id)

            envelope = JobEnvelope(
                job_id=job_id,
                job_type=job_type,
                user_id=user_id,
                payload=DocumentJobPayload(
                    document_id=document_id,
                    vector_backend=vector_backend,
                    source_backend=source_backend,
                    generation=generation,
                    operation_id=operation_id,
                ),
                created_at=now,
                requested_at=now,
                request_id=current_request_id(),
            )
            await self._jobs.put_outbox(envelope)
            await self._queue.publish(envelope)
            try:
                await self._jobs.mark_outbox_sent(user_id=user_id, job_id=job_id)
            except Exception:
                # Publication already succeeded. Leave the outbox pending so
                # reconciliation can safely republish the idempotent envelope.
                logger.exception("Failed to mark published outbox sent job_id=%s", job_id)
            logger.info(
                "Enqueued %s job_id=%s user_id=%s document_id=%s",
                job_type,
                job_id,
                user_id,
                document_id,
            )
            return job_id
        except DocumentError:
            raise
        except Exception:
            logger.exception(
                "Failed to enqueue document job type=%s document_id=%s",
                job_type,
                document_id,
            )
            raise DocumentError("enqueue_failed") from None


def _job_id_for(job_type: JobType, document_id: str, generation: int) -> str:
    if job_type == "delete_document":
        return delete_job_id(document_id)
    if job_type == "reindex_document":
        return reindex_job_id(document_id, generation)
    return ingest_job_id(document_id)
