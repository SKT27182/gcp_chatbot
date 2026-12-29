"""Delete document blobs, vectors, and metadata."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.blob.base import BlobStore
from app.providers.document_store.base import DocumentStore
from app.providers.job_store.base import JobStore
from app.providers.vector.router import VectorStoreRouter
from app.schema import DocumentError, DocumentJobPayload, JobEnvelope
from app.utils.logger import get_logger

logger = get_logger(__name__)


class DocumentDeleteProcessor:
    def __init__(
        self,
        *,
        jobs: JobStore,
        documents: DocumentStore,
        blobs: BlobStore,
        vectors: VectorStoreRouter,
        settings: Settings,
    ) -> None:
        self._jobs = jobs
        self._documents = documents
        self._blobs = blobs
        self._vectors = vectors
        self._settings = settings

    async def process(self, envelope: JobEnvelope) -> str:
        if envelope.schema_version != 1 or envelope.job_type != "delete_document":
            return await self._fail_permanent(envelope, "unsupported_job_type")
        if not isinstance(envelope.payload, DocumentJobPayload):
            return await self._fail_permanent(envelope, "unsupported_job_type")

        user_id = envelope.user_id
        job_id = envelope.job_id
        document_id = envelope.payload.document_id
        operation_id = envelope.payload.operation_id

        existing = await self._jobs.get_job(user_id=user_id, job_id=job_id)
        if existing is not None and existing.status == "succeeded":
            return "duplicate"

        await self._jobs.create_job(
            job_id=job_id,
            job_type=envelope.job_type,
            user_id=user_id,
            document_id=document_id,
            created_at=envelope.created_at,
        )
        claimed = await self._jobs.claim_job(
            user_id=user_id,
            job_id=job_id,
            lease_seconds=self._settings.document_job_lease_seconds,
        )
        if claimed is None:
            latest = await self._jobs.get_job(user_id=user_id, job_id=job_id)
            if latest is not None and latest.status == "succeeded":
                return "duplicate"
            return "skipped"

        record = await self._documents.get_document(user_id=user_id, document_id=document_id)
        if record is None:
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="succeeded",
                fence_token=claimed.fence_token,
            )
            return "succeeded"
        if operation_id is not None and record.operation_id != operation_id:
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="failed",
                error="stale_operation",
                fence_token=claimed.fence_token,
            )
            return "failed_permanent"

        try:
            owned = await self._documents.update_document(
                user_id=user_id,
                document_id=document_id,
                status="deleting",
                expected_operation_id=operation_id,
            )
            if owned is None:
                return "failed_permanent"
            referenced_backends = {owned.vector_backend, *(target.backend for target in owned.cleanup_targets)}
            if owned.pending_vector_backend:
                referenced_backends.add(owned.pending_vector_backend)
            if any(not self._vectors.is_available(backend) for backend in referenced_backends):
                raise DocumentError("backend_unavailable")
            for backend in self._vectors.available():
                await self._vectors.delete_document(
                    backend=backend,
                    user_id=user_id,
                    document_id=document_id,
                )
            await self._blobs.delete_prefix(f"{user_id}/{document_id}/")
            deleted = await self._documents.delete_document_with_quota(
                user_id=user_id,
                document_id=document_id,
                expected_operation_id=operation_id,
            )
            if not deleted:
                return "failed_permanent"
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="succeeded",
                fence_token=claimed.fence_token,
            )
            logger.info("Deleted document_id=%s user_id=%s", document_id, user_id)
            return "succeeded"
        except Exception:
            logger.exception("Delete failed job_id=%s document_id=%s", job_id, document_id)
            await self._documents.update_document(
                user_id=user_id,
                document_id=document_id,
                status="delete_failed",
                error_code="delete_failed",
                expected_operation_id=operation_id,
            )
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="failed",
                error="delete_failed",
                fence_token=claimed.fence_token,
            )
            raise

    async def _fail_permanent(self, envelope: JobEnvelope, error: str) -> str:
        await self._jobs.create_job(
            job_id=envelope.job_id,
            job_type=envelope.job_type,
            user_id=envelope.user_id,
            document_id=envelope.document_id,
            created_at=envelope.created_at,
        )
        await self._jobs.complete_job(
            user_id=envelope.user_id,
            job_id=envelope.job_id,
            status="failed",
            error=error,
        )
        return "failed_permanent"
