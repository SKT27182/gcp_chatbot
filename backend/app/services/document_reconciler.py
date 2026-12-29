"""Sweep stuck documents and republish pending outbox envelopes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.providers.blob.base import BlobStore
from app.providers.document_store.base import DocumentStore
from app.providers.job_store.base import JobStore
from app.providers.queue.base import QueueClient
from app.schema import DocumentRecord
from app.services.document_job_service import (
    DocumentJobService,
    delete_job_id,
    ingest_job_id,
    reindex_job_id,
)
from app.utils.logger import get_logger
from app.providers.vector.router import VectorStoreRouter
from app.services.vector_cleanup import cleanup_vectors

logger = get_logger(__name__)


class DocumentReconciler:
    def __init__(
        self,
        *,
        documents: DocumentStore,
        jobs: JobStore,
        queue: QueueClient,
        document_jobs: DocumentJobService,
        settings: Settings,
        blobs: BlobStore | None = None,
        vectors: VectorStoreRouter | None = None,
    ) -> None:
        self._documents = documents
        self._jobs = jobs
        self._queue = queue
        self._document_jobs = document_jobs
        self._settings = settings
        self._blobs = blobs
        self._vectors = vectors

    async def run_all(self) -> dict[str, int]:
        totals = {"outbox": 0, "stuck_queued": 0, "stuck_processing": 0, "stuck_deleting": 0, "stale_uploads": 0}
        totals["chunking_rebuild"] = await self._rebuild_chunking()
        totals["cleanup"] = await self._cleanup()
        totals["outbox"] = await self._drain_outbox()
        cutoff = datetime.now(UTC) - timedelta(
            seconds=max(
                self._settings.document_job_lease_seconds,
                self._settings.signed_url_ttl_seconds,
            )
        )
        while True:
            stale = await self._documents.list_stale_documents(before=cutoff, limit=500)
            if not stale:
                break
            for doc in stale:
                await self._reconcile_document(doc.user_id, doc, totals)
            if len(stale) < 500:
                break
        logger.info("Reconcile all stats=%s", totals)
        return totals

    async def _rebuild_chunking(self, user_id: str | None = None) -> int:
        if self._blobs is None or self._vectors is None:
            return 0
        from app.services.document_service import DocumentService
        service = DocumentService(documents=self._documents, blobs=self._blobs, jobs=self._jobs,
            vectors=self._vectors, document_jobs=self._document_jobs, settings=self._settings)
        count, after_path = 0, None
        while True:
            if user_id:
                settings = await self._documents.get_settings(user_id=user_id)
                pending = [(user_id, settings)] if settings.rebuild_pending else []
            else:
                pending = await self._documents.list_rebuild_settings(limit=50, after_path=after_path)
            for uid, settings in pending:
                count += await service.rebuild_chunking(user_id=uid, settings=settings)
            if user_id or len(pending) < 50:
                break
            after_path = f"users/{pending[-1][0]}/settings/rag"
        return count

    async def _cleanup(self, user_id: str | None = None) -> int:
        if self._vectors is None:
            return 0
        cleaned = 0
        after_path = None
        while True:
            pending = ([doc for doc in await self._documents.list_documents(user_id=user_id)
                        if doc.cleanup_pending] if user_id else
                       await self._documents.list_cleanup_documents(limit=500, after_path=after_path))
            for doc in pending:
                try:
                    cleaned += int(await cleanup_vectors(self._documents, self._vectors, doc))
                except Exception:
                    logger.exception("Vector cleanup pending document_id=%s", doc.document_id)
            if user_id or len(pending) < 500:
                break
            last = pending[-1]
            after_path = f"users/{last.user_id}/documents/{last.document_id}"
        return cleaned

    async def _drain_outbox(self, *, user_id: str | None = None) -> int:
        sent = 0
        while True:
            pending = await self._jobs.list_pending_outbox(limit=50)
            eligible = [
                envelope
                for envelope in pending
                if user_id is None or envelope.user_id == user_id
            ]
            for envelope in eligible:
                await self._queue.publish(envelope)
                await self._jobs.mark_outbox_sent(
                    user_id=envelope.user_id,
                    job_id=envelope.job_id,
                )
                sent += 1
            if len(pending) < 50 or not eligible:
                break
        return sent

    async def run(self, *, user_id: str, drain_outbox: bool = True) -> dict[str, int]:
        stats = {"outbox": 0, "stuck_queued": 0, "stuck_processing": 0, "stuck_deleting": 0, "stale_uploads": 0}
        stats["chunking_rebuild"] = await self._rebuild_chunking(user_id)
        stats["cleanup"] = await self._cleanup(user_id)
        if drain_outbox:
            stats["outbox"] = await self._drain_outbox(user_id=user_id)

        cutoff = datetime.now(UTC) - timedelta(seconds=self._settings.document_job_lease_seconds)
        upload_cutoff = datetime.now(UTC) - timedelta(seconds=self._settings.signed_url_ttl_seconds)
        docs = await self._documents.list_documents(user_id=user_id)
        for doc in docs:
            updated = doc.updated_at
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=UTC)
            if doc.status == "uploading" and updated < upload_cutoff:
                if self._blobs is not None:
                    try:
                        await self._blobs.delete_prefix(f"{user_id}/{doc.document_id}/")
                    except Exception:
                        logger.exception("Failed to delete stale upload prefix document_id=%s", doc.document_id)
                await self._documents.delete_document_with_quota(
                    user_id=user_id,
                    document_id=doc.document_id,
                )
                stats["stale_uploads"] += 1
                continue
            if updated >= cutoff:
                continue
            if doc.status == "queued":
                await self._requeue(user_id, doc)
                stats["stuck_queued"] += 1
            elif doc.status == "processing":
                await self._requeue(user_id, doc)
                stats["stuck_processing"] += 1
            elif doc.status == "deleting":
                await self._requeue(user_id, doc)
                stats["stuck_deleting"] += 1
        logger.info("Reconcile user_id=%s stats=%s", user_id, stats)
        return stats

    async def _requeue(self, user_id: str, doc: DocumentRecord) -> None:
        job_type = doc.operation_type or (
            "reindex_document" if (doc.pending_generation or doc.generation) > 1 else "ingest_document"
        )
        generation = doc.pending_generation or doc.generation
        job_id = doc.pending_job_id or (
            reindex_job_id(doc.document_id, generation)
            if job_type == "reindex_document"
            else ingest_job_id(doc.document_id)
        )
        if job_type == "delete_document":
            job_id = doc.pending_job_id or delete_job_id(doc.document_id)
        await self._document_jobs.enqueue(
            job_type=job_type,
            user_id=user_id,
            document_id=doc.document_id,
            vector_backend=doc.pending_vector_backend or doc.vector_backend,
            source_backend=doc.vector_backend,
            generation=generation,
            job_id=job_id,
            operation_id=doc.operation_id,
        )
        await self._documents.update_document(
            user_id=user_id,
            document_id=doc.document_id,
            expected_operation_id=doc.operation_id,
        )

    async def _reconcile_document(
        self,
        user_id: str,
        doc: DocumentRecord,
        stats: dict[str, int],
    ) -> None:
        if doc.status == "uploading":
            if self._blobs is not None:
                try:
                    await self._blobs.delete_prefix(f"{user_id}/{doc.document_id}/")
                except Exception:
                    logger.exception(
                        "Failed to delete stale upload prefix document_id=%s",
                        doc.document_id,
                    )
            await self._documents.delete_document_with_quota(
                user_id=user_id,
                document_id=doc.document_id,
            )
            stats["stale_uploads"] += 1
            return
        await self._requeue(user_id, doc)
        if doc.status == "queued":
            stats["stuck_queued"] += 1
        elif doc.status == "processing":
            stats["stuck_processing"] += 1
        elif doc.status == "deleting":
            stats["stuck_deleting"] += 1
