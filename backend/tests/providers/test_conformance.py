"""Provider conformance tests for memory adapters."""

from __future__ import annotations

import pytest

from app.providers.blob.memory import MemoryBlobStore
from app.providers.document_store.memory import MemoryDocumentStore
from app.providers.embeddings.memory import MemoryEmbeddingClient
from app.providers.job_store.memory import MemoryJobStore
from app.providers.queue.memory import MemoryQueueClient
from app.providers.reranker.identity import IdentityReranker
from app.providers.vector.base import VectorHit, VectorRecord
from app.providers.vector.memory import MemoryVectorStore
from app.schema import DocumentChunk, DocumentRecord, JobEnvelope, DocumentJobPayload
from app.services.document_job_service import DocumentJobService
from datetime import UTC, datetime


@pytest.mark.asyncio
async def test_blob_memory_conformance() -> None:
    store = MemoryBlobStore()
    await store.upload("a/b", b"hello", content_type="text/plain")
    head = await store.head("a/b")
    assert head is not None and head.size == 5
    assert await store.download("a/b") == b"hello"
    signed = await store.sign_put("c", content_type="text/plain", expires_in_seconds=60, content_length=4)
    assert "Content-Length" in signed.headers
    assert "x-goog" not in str(signed.headers).lower()
    deleted = await store.delete_prefix("a/")
    assert deleted == 1
    await store.close()


@pytest.mark.asyncio
async def test_document_store_pagination_and_checksum() -> None:
    store = MemoryDocumentStore()
    now = datetime.now(UTC)
    for index in range(3):
        await store.create_document(
            DocumentRecord(
                document_id=f"d{index}",
                user_id="u1",
                filename=f"{index}.md",
                mime_type="text/markdown",
                size_bytes=1,
                checksum_sha256=("a" if index else "b") * 64,
                status="ready",
                source_uri="memory://x",
                created_at=now,
                updated_at=now,
            )
        )
    page = await store.list_documents(user_id="u1", limit=2)
    assert len(page) == 2
    assert await store.list_user_ids() == ["u1"]
    found = await store.find_by_checksum(user_id="u1", checksum_sha256="b" * 64)
    assert found is not None
    await store.close()


@pytest.mark.asyncio
async def test_vector_and_reranker_conformance() -> None:
    store = MemoryVectorStore()
    await store.upsert(
        user_id="u1",
        records=[
            VectorRecord(
                chunk=DocumentChunk(chunk_id="d1:1:0000", document_id="d1", ordinal=0, text="alpha"),
                embedding=[1.0, 0.0],
                generation=1,
            )
        ],
    )
    hits = await store.query(user_id="u1", embedding=[1.0, 0.0], top_k=1)
    ranked = await IdentityReranker().rerank(query="q", hits=hits, top_k=1)
    assert ranked and isinstance(ranked[0], VectorHit)
    await store.close()


@pytest.mark.asyncio
async def test_queue_job_and_embeddings_conformance() -> None:
    queue = MemoryQueueClient()
    jobs = MemoryJobStore()
    embeddings = MemoryEmbeddingClient(dimensions=8)
    envelope = JobEnvelope(
        job_id="j1",
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id="d1"),
        created_at=datetime.now(UTC),
    )
    await queue.publish(envelope)
    await jobs.create_job(job_id="j1", job_type="ingest_document", user_id="u1", document_id="d1")
    vectors = await embeddings.embed_texts(["hello"])
    assert len(vectors[0]) == 8
    await queue.close()
    await jobs.close()
    await embeddings.close()


@pytest.mark.asyncio
async def test_document_quota_is_reusable_after_idempotent_delete() -> None:
    store = MemoryDocumentStore()
    now = datetime.now(UTC)
    first = DocumentRecord(
        document_id="first",
        user_id="u1",
        filename="first.md",
        mime_type="text/markdown",
        size_bytes=5,
        checksum_sha256="a" * 64,
        status="uploading",
        source_uri="memory://first",
        created_at=now,
        updated_at=now,
    )
    assert (
        await store.create_document_with_quota(first, max_docs=1, max_bytes=5)
        is not None
    )
    assert not await store.create_document_with_quota(
        first.model_copy(update={"document_id": "blocked"}),
        max_docs=1,
        max_bytes=10,
    )
    assert await store.delete_document_with_quota(
        user_id="u1",
        document_id="first",
    )
    assert not await store.delete_document_with_quota(
        user_id="u1",
        document_id="first",
    )
    assert (
        await store.create_document_with_quota(
            first.model_copy(update={"document_id": "replacement"}),
            max_docs=1,
            max_bytes=5,
        )
        is not None
    )


@pytest.mark.asyncio
async def test_running_job_rejects_unfenced_completion() -> None:
    jobs = MemoryJobStore()
    await jobs.create_job(
        job_id="j-fenced",
        job_type="ingest_document",
        user_id="u1",
        document_id="d1",
    )
    claimed = await jobs.claim_job(user_id="u1", job_id="j-fenced")
    assert claimed is not None and claimed.fence_token
    refused = await jobs.complete_job(
        user_id="u1",
        job_id="j-fenced",
        status="failed",
    )
    assert refused.status == "running"
    completed = await jobs.complete_job(
        user_id="u1",
        job_id="j-fenced",
        status="succeeded",
        fence_token=claimed.fence_token,
    )
    assert completed.status == "succeeded"


@pytest.mark.asyncio
async def test_post_publish_bookkeeping_failure_leaves_recoverable_outbox() -> None:
    class _BookkeepingFailureStore(MemoryJobStore):
        async def mark_outbox_sent(self, *, user_id: str, job_id: str) -> None:
            _ = user_id, job_id
            raise RuntimeError("firestore unavailable after publish")

    jobs = _BookkeepingFailureStore()
    queue = MemoryQueueClient()
    service = DocumentJobService(queue=queue, jobs=jobs)
    await service.enqueue(
        job_type="ingest_document",
        user_id="u1",
        document_id="d1",
    )

    record = await jobs.get_job(user_id="u1", job_id="ingest:d1")
    assert record is not None and record.status == "queued"
    assert len(queue.published) == 1
    assert len(await jobs.list_pending_outbox()) == 1
