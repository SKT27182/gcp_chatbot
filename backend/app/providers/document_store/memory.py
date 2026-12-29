"""In-memory document metadata store for tests."""

from __future__ import annotations

from datetime import UTC, datetime

from app.schema import (
    DocumentOperation,
    DocumentRecord,
    DocumentStage,
    DocumentStatus,
    RagSettings,
    RagSettingsUpdate,
    VectorBackend,
    VectorCleanupTarget,
    document_update_fields,
)


class MemoryDocumentStore:
    def __init__(self) -> None:
        self._docs: dict[tuple[str, str], DocumentRecord] = {}
        self._settings: dict[str, RagSettings] = {}
        self._quota: dict[str, tuple[int, int]] = {}

    async def get_settings(self, *, user_id: str) -> RagSettings:
        return self._settings.get(user_id, RagSettings())

    async def put_settings(self, *, user_id: str, settings: RagSettings) -> RagSettings:
        self._settings[user_id] = settings
        return settings

    async def update_settings(self, *, user_id: str, update: RagSettingsUpdate) -> RagSettings:
        current = await self.get_settings(user_id=user_id)
        values = update.model_dump(exclude_none=True)
        changed = update.chunking is not None and update.chunking != current.chunking
        settings = RagSettings.model_validate(current.model_dump() | values | {
            "chunking_revision": current.chunking_revision + int(changed),
            "rebuild_pending": current.rebuild_pending or changed,
        })
        self._settings[user_id] = settings
        return settings

    async def list_rebuild_settings(self, *, limit: int = 50, after_path: str | None = None) -> list[tuple[str, RagSettings]]:
        return [(uid, settings) for uid, settings in sorted(self._settings.items())
                if settings.rebuild_pending and (after_path is None or f"users/{uid}/settings/rag" > after_path)][:limit]

    async def finish_rebuild(self, *, user_id: str, revision: int) -> bool:
        current = await self.get_settings(user_id=user_id)
        if current.chunking_revision != revision:
            return False
        self._settings[user_id] = current.model_copy(update={"rebuild_pending": False})
        return True

    async def create_document(self, record: DocumentRecord) -> DocumentRecord:
        self._docs[(record.user_id, record.document_id)] = record
        return record

    async def create_document_with_quota(
        self,
        record: DocumentRecord,
        *,
        max_docs: int,
        max_bytes: int,
    ) -> DocumentRecord | None:
        key = (record.user_id, record.document_id)
        if key in self._docs:
            raise ValueError("document_exists")
        count, total = self._quota.get(record.user_id, (0, 0))
        if count + 1 > max_docs or total + record.size_bytes > max_bytes:
            return None
        self._quota[record.user_id] = (count + 1, total + record.size_bytes)
        self._docs[key] = record
        return record

    async def get_document(self, *, user_id: str, document_id: str) -> DocumentRecord | None:
        return self._docs.get((user_id, document_id))

    async def list_documents(
        self,
        *,
        user_id: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> list[DocumentRecord]:
        docs = [doc for (uid, _), doc in self._docs.items() if uid == user_id]
        docs.sort(key=lambda d: d.updated_at, reverse=True)
        start = 0
        if cursor:
            for index, doc in enumerate(docs):
                if doc.document_id == cursor:
                    start = index + 1
                    break
        return docs[start : start + max(1, limit)]

    async def list_user_ids(self, *, limit: int = 500) -> list[str]:
        ids = sorted({uid for uid, _ in self._docs})
        return ids[: max(1, limit)]

    async def list_stale_documents(
        self,
        *,
        before: datetime,
        limit: int = 500,
    ) -> list[DocumentRecord]:
        docs = [
            doc
            for doc in self._docs.values()
            if doc.status in ("uploading", "queued", "processing", "deleting")
            and doc.updated_at < before
        ]
        docs.sort(key=lambda doc: doc.updated_at)
        return docs[: max(1, limit)]

    async def list_cleanup_documents(self, *, limit: int = 500, after_path: str | None = None) -> list[DocumentRecord]:
        docs = sorted((doc for doc in self._docs.values() if doc.cleanup_pending),
                      key=lambda doc: f"users/{doc.user_id}/documents/{doc.document_id}")
        return [doc for doc in docs if after_path is None or
                f"users/{doc.user_id}/documents/{doc.document_id}" > after_path][:limit]

    async def find_by_checksum(
        self, *, user_id: str, checksum_sha256: str
    ) -> DocumentRecord | None:
        matches = [
            doc
            for (uid, _), doc in self._docs.items()
            if uid == user_id
            and doc.checksum_sha256 == checksum_sha256
            and doc.status == "ready"
        ]
        matches.sort(key=lambda d: d.updated_at, reverse=True)
        return matches[0] if matches else None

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
        record = self._docs.get((user_id, document_id))
        if record is None:
            return None
        if expected_status is not None and record.status != expected_status:
            return None
        if expected_version is not None and record.status_version != expected_version:
            return None
        if expected_operation_id is not None and record.operation_id != expected_operation_id:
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
            status_version=record.status_version + 1,
            now=datetime.now(UTC),
        )
        updated = DocumentRecord.model_validate({**record.model_dump(), **updates})
        self._docs[(user_id, document_id)] = updated
        return updated

    async def delete_document(self, *, user_id: str, document_id: str) -> bool:
        return self._docs.pop((user_id, document_id), None) is not None

    async def delete_document_with_quota(
        self,
        *,
        user_id: str,
        document_id: str,
        expected_operation_id: str | None = None,
    ) -> bool:
        key = (user_id, document_id)
        record = self._docs.get(key)
        if record is None:
            return False
        if expected_operation_id is not None and record.operation_id != expected_operation_id:
            return False
        count, total = self._quota.get(user_id, (0, 0))
        self._quota[user_id] = (
            max(0, count - 1),
            max(0, total - record.size_bytes),
        )
        del self._docs[key]
        return True

    async def reconcile_size(
        self,
        *,
        user_id: str,
        document_id: str,
        expected_size: int,
        actual_size: int,
        max_bytes: int,
    ) -> DocumentRecord | None:
        key = (user_id, document_id)
        record = self._docs.get(key)
        if record is None or record.size_bytes != expected_size:
            return None
        count, total = self._quota.get(user_id, (0, 0))
        adjusted = total + actual_size - expected_size
        if adjusted > max_bytes:
            return None
        now = datetime.now(UTC)
        updated = record.model_copy(
            update={
                "size_bytes": actual_size,
                "status_version": record.status_version + 1,
                "updated_at": now,
            }
        )
        self._quota[user_id] = (count, max(0, adjusted))
        self._docs[key] = updated
        return updated

    async def usage(self, *, user_id: str) -> tuple[int, int]:
        docs = [
            doc
            for (uid, _), doc in self._docs.items()
            if uid == user_id and doc.status != "deleting"
        ]
        return len(docs), sum(doc.size_bytes for doc in docs)

    async def reserve_quota(
        self,
        *,
        user_id: str,
        docs: int,
        nbytes: int,
        max_docs: int,
        max_bytes: int,
    ) -> bool:
        count, total = self._quota.get(user_id, (0, 0))
        if count + docs > max_docs or total + nbytes > max_bytes:
            return False
        self._quota[user_id] = (count + docs, total + nbytes)
        return True

    async def release_quota(self, *, user_id: str, docs: int, nbytes: int) -> None:
        count, total = self._quota.get(user_id, (0, 0))
        self._quota[user_id] = (max(0, count - docs), max(0, total - nbytes))

    async def close(self) -> None:
        return None
