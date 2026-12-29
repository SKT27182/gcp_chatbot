"""Document metadata store protocol."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from app.schema import (
    DocumentOperation,
    DocumentRecord,
    DocumentStage,
    DocumentStatus,
    RagSettings,
    RagSettingsUpdate,
    VectorBackend,
    VectorCleanupTarget,
)


@runtime_checkable
class DocumentStore(Protocol):
    async def get_settings(self, *, user_id: str) -> RagSettings: ...

    async def put_settings(self, *, user_id: str, settings: RagSettings) -> RagSettings: ...

    async def update_settings(self, *, user_id: str, update: RagSettingsUpdate) -> RagSettings: ...

    async def list_rebuild_settings(self, *, limit: int = 50, after_path: str | None = None) -> list[tuple[str, RagSettings]]: ...

    async def finish_rebuild(self, *, user_id: str, revision: int) -> bool: ...

    async def create_document(self, record: DocumentRecord) -> DocumentRecord: ...

    async def create_document_with_quota(
        self,
        record: DocumentRecord,
        *,
        max_docs: int,
        max_bytes: int,
    ) -> DocumentRecord | None:
        """Atomically reserve quota and create a document; return None when over quota."""
        ...

    async def get_document(self, *, user_id: str, document_id: str) -> DocumentRecord | None: ...

    async def list_documents(
        self,
        *,
        user_id: str,
        limit: int = 100,
        cursor: str | None = None,
    ) -> list[DocumentRecord]: ...

    async def list_user_ids(self, *, limit: int = 500) -> list[str]: ...

    async def list_stale_documents(
        self,
        *,
        before: datetime,
        limit: int = 500,
    ) -> list[DocumentRecord]:
        """Return stale nonterminal documents across tenants for reconciliation."""
        ...

    async def list_cleanup_documents(self, *, limit: int = 500, after_path: str | None = None) -> list[DocumentRecord]:
        ...

    async def find_by_checksum(
        self, *, user_id: str, checksum_sha256: str
    ) -> DocumentRecord | None: ...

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
    ) -> DocumentRecord | None: ...

    async def delete_document(self, *, user_id: str, document_id: str) -> bool: ...

    async def delete_document_with_quota(
        self,
        *,
        user_id: str,
        document_id: str,
        expected_operation_id: str | None = None,
    ) -> bool:
        """Atomically delete metadata and release its reserved quota exactly once."""
        ...

    async def reconcile_size(
        self,
        *,
        user_id: str,
        document_id: str,
        expected_size: int,
        actual_size: int,
        max_bytes: int,
    ) -> DocumentRecord | None:
        """Atomically reconcile reserved bytes and stored size; None means quota/CAS failure."""
        ...

    async def usage(self, *, user_id: str) -> tuple[int, int]:
        """Return (document_count, total_bytes) excluding deleting docs."""
        ...

    async def close(self) -> None: ...

    async def reserve_quota(
        self,
        *,
        user_id: str,
        docs: int,
        nbytes: int,
        max_docs: int,
        max_bytes: int,
    ) -> bool: ...

    async def release_quota(self, *, user_id: str, docs: int, nbytes: int) -> None: ...
