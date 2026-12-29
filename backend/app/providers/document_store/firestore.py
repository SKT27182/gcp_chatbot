"""Firestore document metadata adapter."""

from __future__ import annotations

from datetime import UTC, datetime

from google.cloud import firestore

from app.core.config import Settings
from app.schema import (
    DocumentOperation,
    DocumentRecord,
    DocumentStage,
    DocumentStatus,
    RagSettings,
    RagSettingsUpdate,
    VectorBackend,
    VectorCleanupTarget,
    default_progress,
    default_stage,
    document_update_fields,
)
from app.utils.logger import get_logger

logger = get_logger(__name__)


class FirestoreDocumentStore:
    def __init__(self, settings: Settings) -> None:
        if not settings.gcp_project_id:
            raise ValueError("GCP_PROJECT_ID is required for Firestore")
        kwargs: dict[str, str] = {"project": settings.gcp_project_id}
        if settings.firestore_database and settings.firestore_database != "(default)":
            kwargs["database"] = settings.firestore_database
        self._client = firestore.AsyncClient(**kwargs)

    def _settings_ref(self, user_id: str) -> firestore.AsyncDocumentReference:
        return (
            self._client.collection("users")
            .document(user_id)
            .collection("settings")
            .document("rag")
        )

    def _doc_ref(self, user_id: str, document_id: str) -> firestore.AsyncDocumentReference:
        return (
            self._client.collection("users")
            .document(user_id)
            .collection("documents")
            .document(document_id)
        )

    def _docs_col(self, user_id: str) -> firestore.AsyncCollectionReference:
        return self._client.collection("users").document(user_id).collection("documents")

    @staticmethod
    def _from_doc(document_id: str, data: dict) -> DocumentRecord:
        status = data.get("status", "uploading")
        stage = data.get("stage") or default_stage(status)
        progress = data.get("progress")
        if progress is None:
            progress = default_progress(status)
        return DocumentRecord(
            document_id=document_id,
            user_id=str(data.get("user_id", "")),
            filename=str(data.get("filename", "")),
            mime_type=str(data.get("mime_type", "")),
            size_bytes=int(data.get("size_bytes") or 0),
            checksum_sha256=str(data.get("checksum") or data.get("checksum_sha256", "")),
            status=status,
            stage=stage,
            progress=int(progress),
            progress_current=data.get("progress_current"),
            progress_total=data.get("progress_total"),
            vector_backend=data.get("vector_backend", "firestore"),
            chunk_count=int(data.get("chunk_count") or 0),
            generation=int(data.get("generation") or 1),
            generation_counter=int(data.get("generation_counter") or data.get("generation") or 1),
            parse_cache_version=int(data.get("parse_cache_version") or 0),
            chunking_revision=data.get("chunking_revision"),
            failure_retryable=bool(data.get("failure_retryable", False)),
            failed_operation_type=data.get("failed_operation_type"),
            cleanup_pending=bool(data.get("cleanup_pending", False)),
            cleanup_targets=data.get("cleanup_targets") or [],
            status_version=int(data.get("status_version") or 0),
            tombstone=bool(data.get("tombstone") or False),
            pending_vector_backend=data.get("pending_vector_backend"),
            pending_generation=data.get("pending_generation"),
            operation_id=data.get("operation_id"),
            operation_type=data.get("operation_type"),
            pending_job_id=data.get("pending_job_id"),
            reindex_error_code=data.get("reindex_error_code"),
            truncated=bool(data.get("truncated") or False),
            source_page_count=data.get("source_page_count"),
            indexed_page_count=data.get("indexed_page_count"),
            truncation_reason=data.get("truncation_reason"),
            error_code=data.get("error_code"),
            source_uri=str(data.get("source_uri") or data.get("gcs_uri", "")),
            created_at=data.get("created_at") or datetime.now(UTC),
            updated_at=data.get("updated_at") or datetime.now(UTC),
        )

    async def get_settings(self, *, user_id: str) -> RagSettings:
        snap = await self._settings_ref(user_id).get()
        if not snap.exists:
            return RagSettings()
        data = snap.to_dict() or {}
        backend = data.get("default_backend", "firestore")
        if backend not in ("firestore", "vertex"):
            backend = "firestore"
        return RagSettings.model_validate({**data, "default_backend": backend})

    async def put_settings(self, *, user_id: str, settings: RagSettings) -> RagSettings:
        await self._settings_ref(user_id).set({**settings.model_dump(), "updated_at": datetime.now(UTC)}, merge=True)
        return settings

    async def update_settings(self, *, user_id: str, update: RagSettingsUpdate) -> RagSettings:
        ref = self._settings_ref(user_id)
        @firestore.async_transactional
        async def commit(transaction):
            snap = await ref.get(transaction=transaction)
            current = RagSettings.model_validate(snap.to_dict() or {})
            changed = update.chunking is not None and update.chunking != current.chunking
            settings = RagSettings.model_validate(current.model_dump() | update.model_dump(exclude_none=True) | {
                "chunking_revision": current.chunking_revision + int(changed),
                "rebuild_pending": current.rebuild_pending or changed,
            })
            transaction.set(ref, {**settings.model_dump(), "updated_at": datetime.now(UTC)})
            return settings
        return await commit(self._client.transaction())

    async def list_rebuild_settings(self, *, limit: int = 50, after_path: str | None = None) -> list[tuple[str, RagSettings]]:
        query = self._client.collection_group("settings").where("rebuild_pending", "==", True).order_by("__name__").limit(limit)
        if after_path:
            query = query.start_after({"__name__": self._client.document(after_path)})
        result = []
        async for snap in query.stream():
            if snap.id == "rag":
                result.append((snap.reference.parent.parent.id, RagSettings.model_validate(snap.to_dict() or {})))
        return result

    async def finish_rebuild(self, *, user_id: str, revision: int) -> bool:
        ref = self._settings_ref(user_id)
        @firestore.async_transactional
        async def commit(transaction):
            snap = await ref.get(transaction=transaction)
            data = snap.to_dict() or {}
            if data.get("chunking_revision", 0) != revision:
                return False
            transaction.set(ref, {"rebuild_pending": False}, merge=True)
            return True
        return await commit(self._client.transaction())

    async def create_document(self, record: DocumentRecord) -> DocumentRecord:
        ref = self._doc_ref(record.user_id, record.document_id)

        @firestore.async_transactional
        async def _create(transaction: firestore.AsyncTransaction) -> DocumentRecord:
            snap = await ref.get(transaction=transaction)
            if snap.exists:
                raise ValueError("document_exists")
            transaction.set(ref, record.model_dump())
            return record

        return await _create(self._client.transaction())

    async def create_document_with_quota(
        self,
        record: DocumentRecord,
        *,
        max_docs: int,
        max_bytes: int,
    ) -> DocumentRecord | None:
        doc_ref = self._doc_ref(record.user_id, record.document_id)
        usage_ref = self._usage_ref(record.user_id)

        @firestore.async_transactional
        async def _create(
            transaction: firestore.AsyncTransaction,
        ) -> DocumentRecord | None:
            doc_snap = await doc_ref.get(transaction=transaction)
            usage_snap = await usage_ref.get(transaction=transaction)
            if doc_snap.exists:
                raise ValueError("document_exists")
            usage = usage_snap.to_dict() or {}
            count = int(usage.get("document_count") or 0)
            total = int(usage.get("total_bytes") or 0)
            if count + 1 > max_docs or total + record.size_bytes > max_bytes:
                return None
            now = datetime.now(UTC)
            transaction.set(doc_ref, record.model_dump())
            transaction.set(
                usage_ref,
                {
                    "document_count": count + 1,
                    "total_bytes": total + record.size_bytes,
                    "updated_at": now,
                },
                merge=True,
            )
            return record

        return await _create(self._client.transaction())

    async def get_document(self, *, user_id: str, document_id: str) -> DocumentRecord | None:
        snap = await self._doc_ref(user_id, document_id).get()
        if not snap.exists:
            return None
        return self._from_doc(document_id, snap.to_dict() or {})

    async def list_documents(
        self,
        *,
        user_id: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> list[DocumentRecord]:
        query = self._docs_col(user_id).order_by(
            "updated_at",
            direction=firestore.Query.DESCENDING,
        )
        docs: list[DocumentRecord] = []
        skipping = bool(cursor)
        async for snap in query.stream():
            if skipping:
                if snap.id == cursor:
                    skipping = False
                continue
            docs.append(self._from_doc(snap.id, snap.to_dict() or {}))
            if len(docs) >= max(1, limit):
                break
        return docs

    async def list_user_ids(self, *, limit: int = 500) -> list[str]:
        ids: list[str] = []
        async for snap in self._client.collection("users").limit(max(1, limit)).stream():
            ids.append(snap.id)
        return ids

    async def list_stale_documents(
        self,
        *,
        before: datetime,
        limit: int = 500,
    ) -> list[DocumentRecord]:
        query = (
            self._client.collection_group("documents")
            .where(
                "status",
                "in",
                ["uploading", "queued", "processing", "deleting"],
            )
            .where("updated_at", "<", before)
            .order_by("updated_at")
            .limit(max(1, limit))
        )
        docs: list[DocumentRecord] = []
        async for snap in query.stream():
            data = snap.to_dict() or {}
            docs.append(self._from_doc(snap.id, data))
        return docs

    async def list_cleanup_documents(self, *, limit: int = 500, after_path: str | None = None) -> list[DocumentRecord]:
        query = self._client.collection_group("documents").where("cleanup_pending", "==", True).order_by("__name__").limit(limit)
        if after_path is not None:
            query = query.start_after({"__name__": self._client.document(after_path)})
        return [self._from_doc(snap.id, snap.to_dict() or {}) async for snap in query.stream()]

    async def find_by_checksum(
        self, *, user_id: str, checksum_sha256: str
    ) -> DocumentRecord | None:
        query = (
            self._docs_col(user_id)
            .where("checksum_sha256", "==", checksum_sha256)
            .where("status", "==", "ready")
            .limit(1)
        )
        async for snap in query.stream():
            return self._from_doc(snap.id, snap.to_dict() or {})
        return None

    async def update_document(
        self,
        *,
        user_id: str,
        document_id: str,
        status: DocumentStatus | None = None,
        stage: DocumentStage | None = None,
        progress: int | None = None,
        progress_current: int | None = None,
        progress_total: int | None = None,
        chunk_count: int | None = None,
        error_code: str | None = None,
        vector_backend: VectorBackend | None = None,
        size_bytes: int | None = None,
        generation: int | None = None,
        tombstone: bool | None = None,
        pending_vector_backend: VectorBackend | None = None,
        pending_generation: int | None = None,
        operation_id: str | None = None,
        operation_type: DocumentOperation | None = None,
        pending_job_id: str | None = None,
        reindex_error_code: str | None = None,
        truncated: bool | None = None,
        source_page_count: int | None = None,
        indexed_page_count: int | None = None,
        truncation_reason: str | None = None,
        clear_pending: bool = False,
        generation_counter: int | None = None,
        parse_cache_version: int | None = None,
        chunking_revision: int | None = None,
        failure_retryable: bool | None = None,
        failed_operation_type: DocumentOperation | None = None,
        cleanup_targets: list[VectorCleanupTarget] | None = None,
        cleanup_pending: bool | None = None,
        expected_status: DocumentStatus | None = None,
        expected_version: int | None = None,
        expected_operation_id: str | None = None,
    ) -> DocumentRecord | None:
        ref = self._doc_ref(user_id, document_id)

        @firestore.async_transactional
        async def _update(transaction: firestore.AsyncTransaction) -> DocumentRecord | None:
            snap = await ref.get(transaction=transaction)
            if not snap.exists:
                return None
            data = snap.to_dict() or {}
            if expected_status is not None and data.get("status") != expected_status:
                return None
            current_version = int(data.get("status_version") or 0)
            if expected_version is not None and current_version != expected_version:
                return None
            if expected_operation_id is not None and data.get("operation_id") != expected_operation_id:
                return None
            updates = document_update_fields(
                status=status,
                stage=stage,
                progress=progress,
                progress_current=progress_current,
                progress_total=progress_total,
                chunk_count=chunk_count,
                error_code=error_code,
                vector_backend=vector_backend,
                size_bytes=size_bytes,
                generation=generation,
                tombstone=tombstone,
                pending_vector_backend=pending_vector_backend,
                pending_generation=pending_generation,
                operation_id=operation_id,
                operation_type=operation_type,
                pending_job_id=pending_job_id,
                reindex_error_code=reindex_error_code,
                truncated=truncated,
                source_page_count=source_page_count,
                indexed_page_count=indexed_page_count,
                truncation_reason=truncation_reason,
                clear_pending=clear_pending,
                generation_counter=generation_counter,
            parse_cache_version=parse_cache_version,
            chunking_revision=chunking_revision,
                failure_retryable=failure_retryable,
                failed_operation_type=failed_operation_type,
                cleanup_targets=cleanup_targets,
                cleanup_pending=cleanup_pending,
                status_version=current_version + 1,
                now=datetime.now(UTC),
            )
            transaction.update(ref, updates)
            return self._from_doc(document_id, {**data, **updates})

        return await _update(self._client.transaction())

    async def delete_document(self, *, user_id: str, document_id: str) -> bool:
        ref = self._doc_ref(user_id, document_id)
        snap = await ref.get()
        if not snap.exists:
            return False
        await ref.delete()
        return True

    async def delete_document_with_quota(
        self,
        *,
        user_id: str,
        document_id: str,
        expected_operation_id: str | None = None,
    ) -> bool:
        doc_ref = self._doc_ref(user_id, document_id)
        usage_ref = self._usage_ref(user_id)

        @firestore.async_transactional
        async def _delete(transaction: firestore.AsyncTransaction) -> bool:
            doc_snap = await doc_ref.get(transaction=transaction)
            if not doc_snap.exists:
                return False
            usage_snap = await usage_ref.get(transaction=transaction)
            data = doc_snap.to_dict() or {}
            if expected_operation_id is not None and data.get("operation_id") != expected_operation_id:
                return False
            usage = usage_snap.to_dict() or {}
            count = max(0, int(usage.get("document_count") or 0) - 1)
            total = max(
                0,
                int(usage.get("total_bytes") or 0) - int(data.get("size_bytes") or 0),
            )
            transaction.delete(doc_ref)
            transaction.set(
                usage_ref,
                {
                    "document_count": count,
                    "total_bytes": total,
                    "updated_at": datetime.now(UTC),
                },
                merge=True,
            )
            return True

        return await _delete(self._client.transaction())

    async def reconcile_size(
        self,
        *,
        user_id: str,
        document_id: str,
        expected_size: int,
        actual_size: int,
        max_bytes: int,
    ) -> DocumentRecord | None:
        doc_ref = self._doc_ref(user_id, document_id)
        usage_ref = self._usage_ref(user_id)

        @firestore.async_transactional
        async def _reconcile(
            transaction: firestore.AsyncTransaction,
        ) -> DocumentRecord | None:
            doc_snap = await doc_ref.get(transaction=transaction)
            usage_snap = await usage_ref.get(transaction=transaction)
            if not doc_snap.exists:
                return None
            data = doc_snap.to_dict() or {}
            if int(data.get("size_bytes") or 0) != expected_size:
                return None
            usage = usage_snap.to_dict() or {}
            total = int(usage.get("total_bytes") or 0)
            adjusted = total + actual_size - expected_size
            if adjusted > max_bytes:
                return None
            current_version = int(data.get("status_version") or 0)
            now = datetime.now(UTC)
            updates = {
                "size_bytes": actual_size,
                "status_version": current_version + 1,
                "updated_at": now,
            }
            transaction.update(doc_ref, updates)
            transaction.set(
                usage_ref,
                {"total_bytes": max(0, adjusted), "updated_at": now},
                merge=True,
            )
            return self._from_doc(document_id, {**data, **updates})

        return await _reconcile(self._client.transaction())

    async def usage(self, *, user_id: str) -> tuple[int, int]:
        count = 0
        total = 0
        async for snap in self._docs_col(user_id).stream():
            data = snap.to_dict() or {}
            if data.get("status") == "deleting":
                continue
            count += 1
            total += int(data.get("size_bytes") or 0)
        return count, total

    def _usage_ref(self, user_id: str) -> firestore.AsyncDocumentReference:
        return self._client.collection("users").document(user_id).collection("usage").document("docs")

    async def reserve_quota(
        self,
        *,
        user_id: str,
        docs: int,
        nbytes: int,
        max_docs: int,
        max_bytes: int,
    ) -> bool:
        ref = self._usage_ref(user_id)

        @firestore.async_transactional
        async def _reserve(transaction: firestore.AsyncTransaction) -> bool:
            snap = await ref.get(transaction=transaction)
            data = snap.to_dict() or {}
            count = int(data.get("document_count") or 0)
            total = int(data.get("total_bytes") or 0)
            if count + docs > max_docs or total + nbytes > max_bytes:
                return False
            payload = {
                "document_count": count + docs,
                "total_bytes": total + nbytes,
                "updated_at": datetime.now(UTC),
            }
            transaction.set(ref, payload, merge=True)
            return True

        return await _reserve(self._client.transaction())

    async def release_quota(self, *, user_id: str, docs: int, nbytes: int) -> None:
        ref = self._usage_ref(user_id)

        @firestore.async_transactional
        async def _release(transaction: firestore.AsyncTransaction) -> None:
            snap = await ref.get(transaction=transaction)
            data = snap.to_dict() or {}
            count = max(0, int(data.get("document_count") or 0) - docs)
            total = max(0, int(data.get("total_bytes") or 0) - nbytes)
            transaction.set(
                ref,
                {"document_count": count, "total_bytes": total, "updated_at": datetime.now(UTC)},
                merge=True,
            )

        await _release(self._client.transaction())

    async def close(self) -> None:
        close = getattr(self._client, "close", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result
