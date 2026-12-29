"""Ingest / reindex pipeline: parse → embed → upsert vectors."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
from collections import defaultdict
from contextlib import suppress

from app.core.config import Settings
from app.providers.blob.base import BlobStore
from app.providers.document_parser.router import ParserRouter
from app.providers.document_store.base import DocumentStore
from app.providers.embeddings.base import EmbeddingClient
from app.providers.job_store.base import JobStore
from app.providers.vector.base import VectorRecord
from app.providers.vector.router import VectorStoreRouter
from app.schema import DocumentChunk, DocumentError, DocumentJobPayload, DocumentStage, DocumentStatus, JobEnvelope, VectorBackend, VectorCleanupTarget
from app.utils.logger import get_logger
from app.services.vector_cleanup import cleanup_vectors

logger = get_logger(__name__)

_TEXT_EMBED_BATCH = 16
_IMAGE_EMBED_BATCH = 4


def source_path(user_id: str, document_id: str) -> str:
    return f"{user_id}/{document_id}/source"


def figure_path(user_id: str, document_id: str, ordinal: int, generation: int | None = None) -> str:
    suffix = f"{generation}/{ordinal}" if generation is not None else str(ordinal)
    return f"{user_id}/{document_id}/figures/{suffix}"


class _IngestAborted(Exception):
    """User deleted the document while ingest was running."""


class DocumentIngestProcessor:
    def __init__(
        self,
        *,
        jobs: JobStore,
        documents: DocumentStore,
        blobs: BlobStore,
        parser: ParserRouter,
        embeddings: EmbeddingClient,
        vectors: VectorStoreRouter,
        settings: Settings,
    ) -> None:
        self._jobs = jobs
        self._documents = documents
        self._blobs = blobs
        self._parser = parser
        self._embeddings = embeddings
        self._vectors = vectors
        self._settings = settings

    async def process(self, envelope: JobEnvelope) -> str:
        if envelope.schema_version != 1:
            return await self._fail_permanent(envelope, "unsupported_schema_version")
        if envelope.job_type not in ("ingest_document", "reindex_document"):
            return await self._fail_permanent(envelope, "unsupported_job_type")
        if not isinstance(envelope.payload, DocumentJobPayload):
            return await self._fail_permanent(envelope, "unsupported_job_type")

        user_id = envelope.user_id
        job_id = envelope.job_id
        document_id = envelope.payload.document_id
        target_backend: VectorBackend = envelope.payload.vector_backend
        source_backend: VectorBackend = envelope.payload.source_backend or target_backend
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
        before_claim = await self._documents.get_document(user_id=user_id, document_id=document_id)
        owns_operation = before_claim is not None and (operation_id is None or before_claim.operation_id == operation_id)
        already_committed = before_claim is not None and before_claim.status == "ready" and before_claim.generation == envelope.payload.generation and before_claim.vector_backend == target_backend and before_claim.operation_id != operation_id
        claimed = await self._jobs.claim_job(
            user_id=user_id,
            job_id=job_id,
            lease_seconds=self._settings.document_job_lease_seconds,
            max_attempts=1, consume_attempt=owns_operation and not already_committed,
        )
        if claimed is None:
            latest = await self._jobs.get_job(user_id=user_id, job_id=job_id)
            if latest is not None and latest.status == "succeeded":
                return "duplicate"
            return "skipped"

        fence = claimed.fence_token
        record = await self._documents.get_document(user_id=user_id, document_id=document_id)
        if record is None:
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="failed",
                error="document_not_found",
                fence_token=fence,
            )
            return "failed_permanent"
        if record.status == "ready" and record.generation == envelope.payload.generation and record.vector_backend == target_backend and record.operation_id != operation_id:
            await self._jobs.complete_job(user_id=user_id, job_id=job_id, status="succeeded", fence_token=fence)
            return "duplicate"
        if operation_id is not None and record.operation_id != operation_id:
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="failed",
                error="stale_operation",
                fence_token=fence,
            )
            return "failed_permanent"

        stage = "parsing"
        wrote_vectors = False
        is_reindex = envelope.job_type == "reindex_document"
        visible_status: DocumentStatus = "processing"
        lease_lost = asyncio.Event()
        owner_task = asyncio.current_task()

        async def _heartbeat_loop() -> None:
            interval = max(
                1.0,
                min(60.0, self._settings.document_job_lease_seconds / 3),
            )
            while True:
                await asyncio.sleep(interval)
                if not fence:
                    continue
                renewed = await self._jobs.renew_lease(
                    user_id=user_id,
                    job_id=job_id,
                    fence_token=fence,
                    lease_seconds=self._settings.document_job_lease_seconds,
                )
                if not renewed:
                    lease_lost.set()
                    if owner_task is not None:
                        owner_task.cancel()
                    return

        heartbeat_task = asyncio.create_task(_heartbeat_loop())
        try:
            await self._abort_if_deleted(
                user_id, job_id, document_id, fence, operation_id
            )
            await self._heartbeat(user_id, job_id, fence)

            if claimed.attempts_exhausted:
                return await self._terminal_failure(envelope, record, fence, "attempts_exhausted", True)
            if not self._vectors.is_available(target_backend):
                raise DocumentError("backend_unavailable")

            await self._set_progress(
                user_id,
                document_id,
                status=visible_status,
                stage="parsing",
                progress=10,
                operation_id=operation_id,
            )
            src = source_path(user_id, document_id)
            try:
                data = await self._blobs.download(src)
            except FileNotFoundError as exc:
                # A missing source cannot satisfy manual Retry eligibility.
                raise DocumentError("document_not_found", permanent=True) from exc
            from app.services.content_sniff import sniff_mime

            sniffed = sniff_mime(data, record.mime_type)
            if sniffed != record.mime_type:
                logger.warning(
                    "MIME sniff mismatch document_id=%s declared=%s sniffed=%s",
                    document_id,
                    record.mime_type,
                    sniffed,
                )
                raise DocumentError("unsupported_mime")
            digest = hashlib.sha256(data).hexdigest()
            if digest != record.checksum_sha256:
                raise DocumentError("checksum_mismatch")

            async def _on_parse_progress(current: int, total: int) -> None:
                await self._abort_if_deleted(
                    user_id, job_id, document_id, fence, operation_id
                )
                total = max(total, 1)
                pct = 10 + int(30 * current / total)
                await self._set_progress(
                    user_id,
                    document_id,
                    status=visible_status,
                    stage="parsing",
                    progress=min(pct, 40),
                    progress_current=current,
                    progress_total=total,
                    operation_id=operation_id,
                )

            from app.services.parsed_content import CACHE_VERSION, load_parsed, save_parsed
            from app.services.configurable_chunking import chunk_parsed
            library_settings = await self._documents.get_settings(user_id=user_id)
            async def check_owner():
                await self._abort_if_deleted(user_id, job_id, document_id, fence, operation_id)
            parsed = await load_parsed(self._blobs, user_id=user_id, document_id=document_id, checksum=digest)
            if parsed is None:
                if record.parse_cache_version:
                    raise DocumentError("parse_cache_invalid")
                parsed = await self._parser.parse(data=data, mime_type=record.mime_type, filename=record.filename,
                    document_id=document_id, source_uri=record.source_uri, source_path=src,
                    on_progress=_on_parse_progress)
                parsed = await save_parsed(self._blobs, parsed, user_id=user_id, document_id=document_id,
                    checksum=digest, source=src, check_owner=check_owner)
            await check_owner()
            await self._documents.update_document(user_id=user_id, document_id=document_id,
                parse_cache_version=CACHE_VERSION, expected_operation_id=operation_id)
            # Semantic splitting performs document embeddings within the same
            # single attempt; failures flow through normal fenced cleanup.
            stage = "embedding"
            await self._set_progress(user_id, document_id, status=visible_status, stage="chunking", progress=35, operation_id=operation_id)
            parsed = await chunk_parsed(parsed, library_settings.chunking, document_id=document_id,
                embeddings=self._embeddings, max_chunks=self._settings.max_chunks_per_doc)
            generation = envelope.payload.generation or record.generation
            for chunk in parsed.chunks:
                chunk.chunk_id = f"{document_id}:{generation}:{chunk.ordinal:04d}"

            await self._abort_if_deleted(
                user_id, job_id, document_id, fence, operation_id
            )

            text_chunks: list[DocumentChunk] = []
            figure_items: list[tuple[DocumentChunk, bytes, str]] = []
            for chunk in parsed.chunks:
                if chunk.kind == "figure" and chunk.image_path:
                    image_bytes = parsed.figure_bytes.get(chunk.image_path)
                    mime = parsed.figure_mime.get(chunk.image_path, "image/png")
                    if image_bytes is None:
                        image_bytes = await self._blobs.download(
                            _absolute_figure_path(user_id, document_id, chunk.image_path, src)
                        )
                    if chunk.image_path != src:
                        dest = figure_path(user_id, document_id, chunk.ordinal, generation)
                        await self._abort_if_deleted(user_id, job_id, document_id, fence, operation_id)
                        await self._blobs.upload(dest, image_bytes, content_type=mime)
                        chunk.image_path = dest
                    figure_items.append((chunk, image_bytes, mime))
                elif chunk.text.strip():
                    text_chunks.append(chunk)

            embed_total = max(len(text_chunks) + len(figure_items), 1)
            await self._set_progress(
                user_id,
                document_id,
                status=visible_status,
                stage="embedding",
                progress=40,
                progress_current=0,
                progress_total=len(text_chunks) + len(figure_items),
                operation_id=operation_id,
            )

            records: list[VectorRecord] = []
            stage = "embedding"

            for start in range(0, len(text_chunks), _TEXT_EMBED_BATCH):
                await self._abort_if_deleted(
                    user_id, job_id, document_id, fence, operation_id
                )
                batch = text_chunks[start : start + _TEXT_EMBED_BATCH]
                vectors = await self._embeddings.embed_texts([chunk.text for chunk in batch])
                for chunk, vector in zip(batch, vectors, strict=True):
                    records.append(
                        VectorRecord(
                            chunk=chunk,
                            embedding=vector,
                            filename=record.filename,
                            mime_type=record.mime_type,
                            generation=generation,
                        )
                    )
                await self._set_progress(
                    user_id,
                    document_id,
                    status=visible_status,
                    stage="embedding",
                    progress=min(40 + int(45 * len(records) / embed_total), 85),
                    progress_current=len(records),
                    progress_total=len(text_chunks) + len(figure_items),
                    operation_id=operation_id,
                )

            by_mime: dict[str, list[tuple[DocumentChunk, bytes]]] = defaultdict(list)
            for chunk, image_bytes, mime in figure_items:
                by_mime[mime].append((chunk, image_bytes))
            for mime, items in by_mime.items():
                for start in range(0, len(items), _IMAGE_EMBED_BATCH):
                    await self._abort_if_deleted(
                        user_id, job_id, document_id, fence, operation_id
                    )
                    batch = items[start : start + _IMAGE_EMBED_BATCH]
                    vectors = await self._embeddings.embed_images(
                        [image for _, image in batch],
                        mime_type=mime,
                    )
                    for (chunk, _), vector in zip(batch, vectors, strict=True):
                        records.append(
                            VectorRecord(
                                chunk=chunk,
                                embedding=vector,
                                filename=record.filename,
                                mime_type=mime,
                                generation=generation,
                            )
                        )
                    await self._set_progress(
                        user_id,
                        document_id,
                        status=visible_status,
                        stage="embedding",
                        progress=min(40 + int(45 * len(records) / embed_total), 85),
                        progress_current=len(records),
                        progress_total=len(text_chunks) + len(figure_items),
                        operation_id=operation_id,
                    )

            if not records:
                raise DocumentError("empty_document")

            await self._abort_if_deleted(
                user_id, job_id, document_id, fence, operation_id
            )
            await self._heartbeat(user_id, job_id, fence)
            stage = "indexing"
            await self._set_progress(
                user_id,
                document_id,
                status=visible_status,
                stage="indexing",
                progress=90,
                operation_id=operation_id,
            )

            old_backend = source_backend
            await self._vectors.delete_document(
                backend=target_backend,
                user_id=user_id,
                document_id=document_id,
                generation=generation,
            )
            wrote_vectors = True
            await self._vectors.upsert(
                backend=target_backend,
                user_id=user_id,
                records=records,
            )
            wrote_vectors = True

            await self._abort_if_deleted(
                user_id, job_id, document_id, fence, operation_id
            )
            retirement = []
            if is_reindex and (old_backend != target_backend or record.generation != generation):
                retirement = [VectorCleanupTarget(backend=old_backend, generation=record.generation)]
            finalized = await self._documents.update_document(
                user_id=user_id,
                document_id=document_id,
                status="ready",
                stage="ready",
                progress=100,
                chunk_count=len(records),
                vector_backend=target_backend,
                generation=generation,
                generation_counter=max(generation, record.generation_counter),
                chunking_revision=library_settings.chunking_revision,
                parse_cache_version=CACHE_VERSION,
                failure_retryable=False, cleanup_targets=retirement, cleanup_pending=bool(retirement),
                truncated=parsed.truncated,
                source_page_count=parsed.source_page_count or parsed.page_count,
                indexed_page_count=parsed.indexed_page_count or parsed.page_count,
                truncation_reason=parsed.truncation_reason,
                clear_pending=True,
                expected_operation_id=operation_id,
            )
            if finalized is None:
                raise _IngestAborted()
            if retirement:
                try:
                    await cleanup_vectors(self._documents, self._vectors, finalized)
                except Exception:
                    logger.exception("Vector retirement pending document_id=%s", document_id)
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="succeeded",
                fence_token=fence,
            )
            logger.info(
                "Ingest succeeded job_id=%s document_id=%s chunks=%s backend=%s",
                job_id,
                document_id,
                len(records),
                target_backend,
            )
            return "succeeded"
        except asyncio.CancelledError:
            if not lease_lost.is_set():
                # Timeout/shutdown interrupted the single processing attempt.
                # Persist failure now when we still own the lease; redelivery
                # only finalizes an abandoned attempt if this write cannot finish.
                with suppress(_IngestAborted):
                    await self._terminal_failure(envelope, record, fence, "attempts_exhausted", True)
                raise
            if wrote_vectors:
                await self._cleanup_aborted_generation(envelope, target_backend)
            return "failed_permanent"
        except _IngestAborted:
            current = await self._documents.get_document(user_id=user_id, document_id=document_id)
            if current is None or current.tombstone:
                await self._blobs.delete_prefix(f"{user_id}/{document_id}/")
            if wrote_vectors:
                await self._cleanup_aborted_generation(envelope, target_backend)
            return "failed_permanent"
        except DocumentError as exc:
            return await self._terminal_failure(envelope, record, fence, exc.code, not exc.permanent)
        except Exception:
            logger.exception("Ingest failed job_id=%s document_id=%s", job_id, document_id)
            code = "parse_failed" if stage == "parsing" else "index_failed"
            return await self._terminal_failure(envelope, record, fence, code, True)
        finally:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task

    async def _cleanup_aborted_generation(self, envelope: JobEnvelope, backend: VectorBackend) -> None:
        current = await self._documents.get_document(user_id=envelope.user_id, document_id=envelope.document_id)
        generation = envelope.payload.generation
        if current is not None:
            # An active generation can remain available during the next reindex.
            from app.schema import document_retrievable
            if current.generation == generation and current.vector_backend == backend and document_retrievable(current):
                return
            # A replacement lease owns this same pending generation. Its next
            # write clears partial data; an old lease must never erase its work.
            if current.operation_id == envelope.payload.operation_id and not current.tombstone:
                return
        await self._vectors.delete_document(backend=backend, user_id=envelope.user_id,
            document_id=envelope.document_id, generation=generation)

    async def _terminal_failure(self, envelope: JobEnvelope, record, fence: str | None, code: str, retryable: bool) -> str:
        await self._abort_if_deleted(envelope.user_id, envelope.job_id, envelope.document_id, fence, envelope.payload.operation_id)
        targets = [] if code == "backend_unavailable" else [VectorCleanupTarget(backend=envelope.payload.vector_backend, generation=envelope.payload.generation)]
        if envelope.job_type == "reindex_document":
            old = VectorCleanupTarget(backend=envelope.payload.source_backend or record.vector_backend, generation=record.generation)
            if old not in targets:
                targets.append(old)
        failed = await self._documents.update_document(
            user_id=envelope.user_id, document_id=envelope.document_id, status="failed", chunk_count=0,
            error_code=code, failure_retryable=retryable, failed_operation_type=envelope.job_type,
            cleanup_targets=targets, cleanup_pending=True, clear_pending=True,
            expected_operation_id=envelope.payload.operation_id,
        )
        if failed is None:
            return "failed_permanent"
        try:
            await cleanup_vectors(self._documents, self._vectors, failed)
        except Exception:
            logger.exception("Failure cleanup pending document_id=%s", envelope.document_id)
        await self._jobs.complete_job(user_id=envelope.user_id, job_id=envelope.job_id,
                                      status="failed", error=code, fence_token=fence)
        return "failed_permanent"

    async def _heartbeat(self, user_id: str, job_id: str, fence: str | None) -> None:
        if not fence:
            return
        renewed = await self._jobs.renew_lease(
            user_id=user_id,
            job_id=job_id,
            fence_token=fence,
            lease_seconds=self._settings.document_job_lease_seconds,
        )
        if not renewed:
            raise _IngestAborted()

    async def _abort_if_deleted(
        self,
        user_id: str,
        job_id: str,
        document_id: str,
        fence: str | None = None,
        operation_id: str | None = None,
    ) -> None:
        if fence:
            job = await self._jobs.get_job(user_id=user_id, job_id=job_id)
            if job is None or job.status != "running" or job.fence_token != fence or (job.lease_expires_at is not None and job.lease_expires_at <= datetime.now(UTC)):
                raise _IngestAborted()
        latest = await self._documents.get_document(user_id=user_id, document_id=document_id)
        stale_operation = (
            operation_id is not None
            and latest is not None
            and latest.operation_id != operation_id
        )
        if (
            latest is None
            or latest.tombstone
            or latest.status in ("deleting", "delete_failed")
            or stale_operation
        ):
            await self._jobs.complete_job(
                user_id=user_id,
                job_id=job_id,
                status="failed",
                error="document_deleted",
                fence_token=fence,
            )
            raise _IngestAborted()

    async def _set_progress(
        self,
        user_id: str,
        document_id: str,
        *,
        status: DocumentStatus,
        stage: DocumentStage,
        progress: int,
        progress_current: int | None = None,
        progress_total: int | None = None,
        chunk_count: int | None = None,
        vector_backend: VectorBackend | None = None,
        error_code: str | None = None,
        operation_id: str | None = None,
    ) -> None:
        await self._documents.update_document(
            user_id=user_id,
            document_id=document_id,
            status=status,
            stage=stage,
            progress=progress,
            progress_current=progress_current,
            progress_total=progress_total,
            chunk_count=chunk_count,
            vector_backend=vector_backend,
            error_code=error_code,
            expected_operation_id=operation_id,
        )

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


def _absolute_figure_path(user_id: str, document_id: str, image_path: str, source: str) -> str:
    if image_path == source or image_path.startswith(f"{user_id}/"):
        return image_path
    if image_path.startswith("figures/"):
        ordinal = image_path.rsplit("/", 1)[-1]
        try:
            return figure_path(user_id, document_id, int(ordinal))
        except ValueError:
            return f"{user_id}/{document_id}/{image_path}"
    return image_path
