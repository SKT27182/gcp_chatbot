"""Document API orchestration: signed upload, complete, list, delete, reindex."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from app.core.config import Settings
from app.providers.blob.base import BlobStore
from app.providers.document_store.base import DocumentStore
from app.providers.job_store.base import JobStore
from app.providers.vector.router import VectorStoreRouter
from app.schema import (
    ALLOWED_MIME_TYPES,
    infer_mime_type,
    DocumentCompleteRequest,
    DocumentError,
    DocumentFileResponse,
    DocumentRecord,
    DocumentReindexRequest,
    DocumentRetryRequest,
    DocumentUploadRequest,
    DocumentUploadResponse,
    JobRecord,
    JobStatusResponse,
    RagBackendInfo,
    RagBackendListResponse,
    RagSettings,
    RagSettingsUpdate,
    VectorBackend,
)
from app.services.document_ingest_processor import figure_path, source_path
from app.services.document_job_service import (
    DocumentJobService,
    delete_job_id,
    ingest_job_id,
    reindex_job_id,
)
from app.utils.logger import get_logger
from app.auth.url_lifetime import cap_url_lifetime

logger = get_logger(__name__)


class DocumentService:
    def __init__(
        self,
        *,
        documents: DocumentStore,
        blobs: BlobStore,
        jobs: JobStore,
        vectors: VectorStoreRouter,
        document_jobs: DocumentJobService,
        settings: Settings,
    ) -> None:
        self._documents = documents
        self._blobs = blobs
        self._jobs = jobs
        self._vectors = vectors
        self._document_jobs = document_jobs
        self._settings = settings

    def list_backends(self) -> RagBackendListResponse:
        backends = [
            RagBackendInfo(id="firestore", label="Firestore", default=True, available=True)
        ]
        if self._vectors.is_available("vertex"):
            backends.append(
                RagBackendInfo(
                    id="vertex",
                    label="Vertex AI Vector Search",
                    default=False,
                    available=True,
                )
            )
        return RagBackendListResponse(backends=backends, default="firestore")

    def require_backend(self, backend: VectorBackend) -> None:
        if not self._vectors.is_available(backend):
            raise DocumentError("backend_unavailable")

    async def get_settings(self, *, user_id: str) -> RagSettings:
        settings = await self._documents.get_settings(user_id=user_id)
        if settings.default_backend == "vertex" and not self._vectors.is_available("vertex"):
            return settings.model_copy(update={"default_backend": "firestore"})
        return settings

    async def put_settings(self, *, user_id: str, update: RagSettingsUpdate) -> RagSettings:
        if update.default_backend == "vertex":
            self.require_backend("vertex")
        saved = await self._documents.update_settings(user_id=user_id, update=update)
        if saved.rebuild_pending:
            # The settings transaction is durable before any fanout. Scheduler
            # recovery resumes interrupted fanout without restarting Failed docs.
            await self.rebuild_chunking(user_id=user_id, settings=saved)
        return await self.get_settings(user_id=user_id)

    async def rebuild_chunking(self, *, user_id: str, settings: RagSettings) -> int:
        from app.utils.logger import get_logger
        logger = get_logger(__name__)
        records = await self._documents.list_documents(user_id=user_id, limit=1000)
        queued = 0
        pending = False
        for record in records:
            if record.tombstone or record.status in ("failed", "delete_failed", "deleting"):
                continue
            if record.status in ("uploading", "queued", "processing") or record.cleanup_pending:
                pending = True
                continue
            # Legacy PDFs are deliberately excluded: owner will delete them.
            # New ingestion records mark their durable parsed-content artifact.
            if record.parse_cache_version == 0 or record.chunking_revision == settings.chunking_revision:
                continue
            pending = True
            try:
                await self.reindex(user_id=user_id, document_id=record.document_id,
                    request=DocumentReindexRequest(vector_backend=record.vector_backend))
                queued += 1
            except Exception:
                logger.exception("Chunking rebuild pending document_id=%s", record.document_id)
        if not pending:
            await self._documents.finish_rebuild(user_id=user_id, revision=settings.chunking_revision)
        return queued

    async def start_upload(
        self,
        *,
        user_id: str,
        request: DocumentUploadRequest,
        max_url_ttl: int | None = None,
    ) -> DocumentUploadResponse:
        mime = infer_mime_type(request.filename, request.mime_type)
        if mime not in ALLOWED_MIME_TYPES:
            raise DocumentError("unsupported_mime")
        if request.size_bytes > self._settings.max_upload_bytes(mime):
            raise DocumentError("too_large")
        if len(request.checksum_sha256) != 64 or any(
            c not in "0123456789abcdef" for c in request.checksum_sha256.lower()
        ):
            raise DocumentError("checksum_mismatch")

        backend = request.vector_backend or (await self.get_settings(user_id=user_id)).default_backend
        self.require_backend(backend)

        await self._sweep_stale_uploads(user_id=user_id)

        duplicate = await self._documents.find_by_checksum(
            user_id=user_id, checksum_sha256=request.checksum_sha256.lower()
        )
        if duplicate is not None and duplicate.vector_backend == backend:
            return DocumentUploadResponse(
                document_id=duplicate.document_id,
                upload_url="",
                headers={},
                expires_in_seconds=0,
                already_indexed=True,
            )

        document_id = str(uuid.uuid4())
        path = source_path(user_id, document_id)
        bucket = self._settings.gcs_documents_bucket or "memory"
        source_uri = f"{self._settings.cloud_provider}://{bucket}/{path}"
        now = datetime.now(UTC)
        record = DocumentRecord(
            document_id=document_id,
            user_id=user_id,
            filename=request.filename,
            mime_type=mime,
            size_bytes=request.size_bytes,
            checksum_sha256=request.checksum_sha256.lower(),
            status="uploading",
            stage="uploading",
            progress=0,
            vector_backend=backend,
            source_uri=source_uri,
            created_at=now,
            updated_at=now,
        )
        created = await self._documents.create_document_with_quota(
            record,
            max_docs=self._settings.max_docs_per_user,
            max_bytes=self._settings.max_user_bytes,
        )
        if created is None:
            raise DocumentError("quota_exceeded")

        try:
            signed = await self._blobs.sign_put(
                path,
                content_type=mime,
                expires_in_seconds=cap_url_lifetime(min(self._settings.signed_url_ttl_seconds, max_url_ttl) if max_url_ttl is not None else self._settings.signed_url_ttl_seconds),
                content_length=request.size_bytes,
                write_policy="create_only",
            )
        except Exception:
            await self._documents.delete_document_with_quota(
                user_id=user_id,
                document_id=document_id,
            )
            raise
        return DocumentUploadResponse(
            document_id=document_id,
            upload_url=signed.url,
            headers=signed.headers,
            expires_in_seconds=signed.expires_in_seconds,
        )

    async def complete_upload(
        self,
        *,
        user_id: str,
        document_id: str,
        request: DocumentCompleteRequest | None = None,
    ) -> DocumentRecord:
        _ = request
        record = await self._require_document(user_id, document_id)
        if record.status == "deleting":
            raise DocumentError("document_deleted")
        if record.status == "failed":
            raise DocumentError("retry_not_allowed")
        if record.status != "uploading":
            return record
        path = source_path(user_id, document_id)
        head = await self._blobs.head(path)
        if head is None:
            raise DocumentError("document_not_found")
        max_file = self._settings.max_upload_bytes(record.mime_type)
        if head.size > max_file:
            await self._blobs.delete(path)
            await self._documents.delete_document_with_quota(
                user_id=user_id,
                document_id=document_id,
            )
            raise DocumentError("too_large")
        if head.size != record.size_bytes:
            logger.warning(
                "Upload size mismatch document_id=%s expected=%s actual=%s",
                document_id,
                record.size_bytes,
                head.size,
            )
            reconciled = await self._documents.reconcile_size(
                user_id=user_id,
                document_id=document_id,
                expected_size=record.size_bytes,
                actual_size=head.size,
                max_bytes=self._settings.max_user_bytes,
            )
            if reconciled is None:
                latest = await self._documents.get_document(
                    user_id=user_id, document_id=document_id
                )
                if latest is None or latest.size_bytes != head.size:
                    await self._blobs.delete(path)
                    await self._documents.delete_document_with_quota(
                        user_id=user_id,
                        document_id=document_id,
                    )
                    raise DocumentError("quota_exceeded")
                record = latest
            else:
                record = reconciled

        operation_id = uuid.uuid4().hex
        job_id = f"ingest:{document_id}:{operation_id}"
        queued = await self._documents.update_document(
            user_id=user_id,
            document_id=document_id,
            status="queued",
            size_bytes=head.size,
            error_code=None,
            pending_vector_backend=record.vector_backend,
            pending_generation=record.generation,
            operation_id=operation_id,
            operation_type="ingest_document",
            pending_job_id=job_id,
            expected_status=record.status,
            expected_version=record.status_version,
        )
        if queued is None:
            latest = await self._require_document(user_id, document_id)
            if latest.status in ("queued", "processing", "ready"):
                return latest
            raise DocumentError("enqueue_failed")
        await self._document_jobs.enqueue(
            job_type="ingest_document",
            user_id=user_id,
            document_id=document_id,
            vector_backend=record.vector_backend,
            source_backend=record.vector_backend,
            generation=record.generation,
            job_id=job_id,
            operation_id=operation_id,
        )
        return queued

    async def list_documents(
        self, *, user_id: str, limit: int = 100, cursor: str | None = None
    ) -> list[DocumentRecord]:
        return await self._documents.list_documents(user_id=user_id, limit=limit, cursor=cursor)

    async def get_document(self, *, user_id: str, document_id: str) -> DocumentRecord:
        return await self._require_document(user_id, document_id)

    async def sign_file(
        self,
        *,
        user_id: str,
        document_id: str,
        disposition: str = "inline",
        max_url_ttl: int | None = None,
    ) -> DocumentFileResponse:
        record = await self._require_document(user_id, document_id)
        if record.status in ("uploading", "deleting"):
            raise DocumentError("document_not_found" if record.status == "uploading" else "document_deleted")
        kind = "attachment" if disposition == "attachment" else "inline"
        safe_name = record.filename.replace('"', "").replace("\n", " ").replace("\r", "")
        response_disposition = f"{kind}; filename=\"{safe_name}\"; filename*=UTF-8''{quote(safe_name)}"
        signed = await self._blobs.sign_get(
            source_path(user_id, document_id),
            expires_in_seconds=cap_url_lifetime(min(self._settings.signed_url_ttl_seconds, max_url_ttl) if max_url_ttl is not None else self._settings.signed_url_ttl_seconds),
            response_disposition=response_disposition,
        )
        return DocumentFileResponse(
            url=signed.url,
            expires_in_seconds=signed.expires_in_seconds,
            filename=record.filename,
            mime_type=record.mime_type,
        )

    async def sign_figure(
        self,
        *,
        user_id: str,
        document_id: str,
        ordinal: int,
        max_url_ttl: int | None = None,
    ) -> DocumentFileResponse:
        record = await self._require_document(user_id, document_id)
        if record.status in ("uploading", "deleting") or record.tombstone:
            raise DocumentError("document_not_found")
        if record.mime_type.startswith("image/") and ordinal == 0:
            path = source_path(user_id, document_id)
            mime_type = record.mime_type
        else:
            path = figure_path(user_id, document_id, ordinal, record.generation)
            mime_type = "image/png"
        signed = await self._blobs.sign_get(
            path,
            expires_in_seconds=cap_url_lifetime(min(self._settings.signed_url_ttl_seconds, max_url_ttl) if max_url_ttl is not None else self._settings.signed_url_ttl_seconds),
        )
        return DocumentFileResponse(
            url=signed.url,
            expires_in_seconds=signed.expires_in_seconds,
            filename=record.filename,
            mime_type=mime_type,
        )

    async def delete_document(self, *, user_id: str, document_id: str) -> DocumentRecord:
        for _ in range(3):
            record = await self._require_document(user_id, document_id)
            if record.status == "deleting" and record.operation_id:
                return record
            operation_id = uuid.uuid4().hex
            job_id = f"delete:{document_id}:{operation_id}"
            updated = await self._documents.update_document(
                user_id=user_id, document_id=document_id, status="deleting", tombstone=True,
                operation_id=operation_id, operation_type="delete_document", pending_job_id=job_id,
                expected_status=record.status, expected_version=record.status_version,
            )
            if updated is None:
                continue
            await self._document_jobs.enqueue(
                job_type="delete_document", user_id=user_id, document_id=document_id,
                vector_backend=record.vector_backend, source_backend=record.vector_backend,
                generation=record.generation, job_id=job_id, operation_id=operation_id,
            )
            return updated
        raise DocumentError("document_conflict")

    async def reindex(
        self,
        *,
        user_id: str,
        document_id: str,
        request: DocumentReindexRequest,
    ) -> DocumentRecord:
        record = await self._require_document(user_id, document_id)
        self.require_backend(request.vector_backend)
        if record.tombstone or record.status in ("deleting", "delete_failed"):
            raise DocumentError("document_deleted")
        if record.status != "ready" or record.operation_id is not None or record.cleanup_pending:
            raise DocumentError("document_busy")
        next_generation = max(record.generation, record.generation_counter) + 1
        operation_id = uuid.uuid4().hex
        job_id = f"reindex:{document_id}:{operation_id}"
        updated = await self._documents.update_document(
            user_id=user_id,
            document_id=document_id,
            status="processing" if record.chunk_count > 0 else "queued",
            pending_vector_backend=request.vector_backend,
            pending_generation=next_generation,
            generation_counter=next_generation,
            failure_retryable=False,
            operation_id=operation_id,
            operation_type="reindex_document",
            pending_job_id=job_id,
            reindex_error_code=None,
            expected_version=record.status_version,
        )
        if updated is None:
            raise DocumentError("document_conflict")
        await self._document_jobs.enqueue(
            job_type="reindex_document",
            user_id=user_id,
            document_id=document_id,
            vector_backend=request.vector_backend,
            source_backend=record.vector_backend,
            generation=next_generation,
            job_id=job_id,
            operation_id=operation_id,
        )
        return updated

    async def retry(self, *, user_id: str, document_id: str, request: DocumentRetryRequest) -> DocumentRecord:
        record = await self._require_document(user_id, document_id)
        if record.tombstone or record.status != "failed" or not record.failure_retryable:
            raise DocumentError("retry_not_allowed")
        if record.cleanup_pending:
            raise DocumentError("cleanup_pending")
        if record.operation_id:
            raise DocumentError("document_busy")
        job_type = record.failed_operation_type or "ingest_document"
        if job_type == "reindex_document" and request.vector_backend is None:
            raise DocumentError("backend_required")
        backend = request.vector_backend or record.vector_backend
        self.require_backend(backend)
        if await self._blobs.head(source_path(user_id, document_id)) is None:
            raise DocumentError("retry_not_allowed")
        generation = max(record.generation, record.generation_counter) + 1
        operation_id = uuid.uuid4().hex
        job_id = f"{job_type}:{document_id}:{operation_id}"
        updated = await self._documents.update_document(
            user_id=user_id, document_id=document_id, status="queued", chunk_count=0,
            pending_vector_backend=backend, pending_generation=generation, generation_counter=generation,
            operation_id=operation_id, operation_type=job_type, pending_job_id=job_id,
            failure_retryable=False, expected_version=record.status_version, expected_status="failed",
        )
        if updated is None:
            raise DocumentError("document_conflict")
        await self._document_jobs.enqueue(job_type=job_type, user_id=user_id, document_id=document_id,
            vector_backend=backend, source_backend=record.vector_backend, generation=generation,
            job_id=job_id, operation_id=operation_id)
        return updated

    async def get_job(self, *, user_id: str, job_id: str) -> JobStatusResponse:
        record: JobRecord | None = await self._jobs.get_job(user_id=user_id, job_id=job_id)
        if record is None:
            raise DocumentError("document_not_found")
        return JobStatusResponse(
            job_id=record.job_id,
            job_type=record.job_type,
            status=record.status,
            document_id=record.document_id,
            session_id=record.session_id,
            attempts=record.attempts,
            last_error=record.last_error,
            updated_at=record.updated_at,
        )

    async def _require_document(self, user_id: str, document_id: str) -> DocumentRecord:
        record = await self._documents.get_document(user_id=user_id, document_id=document_id)
        if record is None:
            raise DocumentError("document_not_found")
        return record

    async def _sweep_stale_uploads(self, *, user_id: str) -> None:
        cutoff = datetime.now(UTC) - timedelta(seconds=self._settings.signed_url_ttl_seconds)
        docs = await self._documents.list_documents(user_id=user_id)
        for doc in docs:
            if doc.status != "uploading":
                continue
            updated = doc.updated_at
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=UTC)
            if updated >= cutoff:
                continue
            prefix = f"{user_id}/{doc.document_id}/"
            try:
                await self._blobs.delete_prefix(prefix)
            except Exception:
                logger.exception("Failed to delete stale upload prefix=%s", prefix)
            await self._documents.delete_document_with_quota(
                user_id=user_id,
                document_id=doc.document_id,
            )
