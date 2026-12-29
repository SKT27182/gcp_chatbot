from datetime import UTC, datetime
import hashlib
import pytest
from app.core.config import Settings
from app.providers.document_store.memory import MemoryDocumentStore
from app.providers.queue.memory import MemoryQueueClient
from app.providers.vector.base import VectorRecord
from app.providers.vector.memory import MemoryVectorStore
from app.providers.vector.router import VectorStoreRouter
from app.schema import DocumentChunk, DocumentError, DocumentJobPayload, DocumentReindexRequest, DocumentRetryRequest, DocumentUploadRequest, JobEnvelope, RagOptions
from app.services.document_reconciler import DocumentReconciler
from app.services.rag_service import RagService
from tests.services.test_rag import _stack


@pytest.mark.parametrize("code,status", [("retry_not_allowed", 409), ("cleanup_pending", 409),
    ("document_conflict", 409), ("document_busy", 409), ("backend_required", 400), ("document_not_found", 404)])
def test_recovery_errors_preserve_safe_code_and_http_status(code, status):
    from app.api.routes.documents import _http_for
    error = DocumentError(code)
    assert error.code == code and _http_for(error).status_code == status


def test_unknown_provider_errors_are_transient_but_corrupt_input_is_permanent():
    assert not DocumentError("unknown_provider_error").permanent
    assert not DocumentError("parse_failed").permanent
    assert DocumentError("parse_failed", permanent=True).permanent


def settings():
    return Settings(environment="test", gcp_project_id="test", documents_enabled=True, embedding_dimensions=8)


async def queued(stack):
    blobs, _, _, _, _, _, service = stack
    payload = b"# Cats\nCats sleep in the sun."
    upload = await service.start_upload(user_id="u1", request=DocumentUploadRequest(
        filename="cats.md", mime_type="text/markdown", size_bytes=len(payload), checksum_sha256=hashlib.sha256(payload).hexdigest()))
    from app.services.document_ingest_processor import source_path
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    return await service.complete_upload(user_id="u1", document_id=upload.document_id)


def envelope(record):
    return JobEnvelope(job_id=record.pending_job_id, job_type=record.operation_type, user_id=record.user_id,
        created_at=datetime.now(UTC), payload=DocumentJobPayload(document_id=record.document_id,
        vector_backend=record.pending_vector_backend, source_backend=record.vector_backend,
        generation=record.pending_generation, operation_id=record.operation_id))


class BrokenParser:
    def __init__(self, permanent=False): self.calls = 0; self.permanent = permanent
    async def parse(self, **kwargs):
        self.calls += 1
        if self.permanent: raise DocumentError("empty_document")
        raise RuntimeError("unexpected provider outage")


@pytest.mark.asyncio
@pytest.mark.parametrize("permanent", [False, True])
async def test_single_failure_and_manual_retry_is_a_new_operation(permanent):
    attempts = 1
    parser = BrokenParser(permanent)
    stack = _stack(settings(), parser=parser)
    _, documents, jobs, _, _, processor, service = stack
    doc = await queued(stack)
    job = envelope(doc)
    assert await processor.process(job) == "failed_permanent"
    assert parser.calls == attempts
    failed = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert failed.status == "failed" and not failed.cleanup_pending
    assert failed.failure_retryable is not permanent
    assert await processor.process(job) == "failed_permanent"
    assert parser.calls == attempts
    assert (await jobs.get_job(user_id="u1", job_id=doc.pending_job_id)).attempts == attempts
    with pytest.raises(DocumentError): await service.complete_upload(user_id="u1", document_id=doc.document_id)
    with pytest.raises(DocumentError): await service.reindex(user_id="u1", document_id=doc.document_id, request=DocumentReindexRequest(vector_backend="firestore"))
    if permanent:
        with pytest.raises(DocumentError): await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest())
    else:
        retried = await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest())
        assert retried.operation_id != doc.operation_id and retried.pending_job_id != doc.pending_job_id
        assert retried.pending_generation > doc.pending_generation
        assert (await jobs.get_job(user_id="u1", job_id=retried.pending_job_id)).attempts == 0
        # Redelivery of the failed operation cannot consume the fresh budget.
        assert await processor.process(job) == "failed_permanent"
        assert (await documents.get_document(user_id="u1", document_id=doc.document_id)).operation_id == retried.operation_id
        assert parser.calls == 1
        assert await processor.process(envelope(retried)) == "failed_permanent"
        assert await processor.process(envelope(retried)) == "failed_permanent"
        assert parser.calls == 2
        assert (await jobs.get_job(user_id="u1", job_id=retried.pending_job_id)).attempts == 1


@pytest.mark.asyncio
async def test_crashed_first_attempt_does_not_parse_again():
    parser = BrokenParser()
    stack = _stack(settings(), parser=parser)
    _, documents, jobs, _, _, processor, _ = stack
    doc = await queued(stack)
    await jobs.claim_job(user_id="u1", job_id=doc.pending_job_id, lease_seconds=-1)
    assert await processor.process(envelope(doc)) == "failed_permanent"
    assert parser.calls == 0
    assert (await jobs.get_job(user_id="u1", job_id=doc.pending_job_id)).attempts == 1
    assert (await documents.get_document(user_id="u1", document_id=doc.document_id)).failure_retryable


@pytest.mark.asyncio
async def test_missing_source_cannot_offer_manual_retry():
    stack = _stack(settings())
    blobs, documents, jobs, _, _, processor, service = stack
    doc = await queued(stack)
    from app.services.document_ingest_processor import source_path
    await blobs.delete(source_path("u1", doc.document_id))
    assert await processor.process(envelope(doc)) == "failed_permanent"
    failed = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert failed.status == "failed" and not failed.failure_retryable
    assert (await jobs.get_job(user_id="u1", job_id=doc.pending_job_id)).attempts == 1
    with pytest.raises(DocumentError) as error:
        await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest())
    assert error.value.code == "retry_not_allowed"


class PartialVectors(MemoryVectorStore):
    failing = False
    cleanup_failing = False
    async def upsert(self, *, user_id, records):
        await super().upsert(user_id=user_id, records=records[:1])
        if self.failing: raise RuntimeError("partial write")
    async def delete_document(self, **kwargs):
        if self.cleanup_failing: raise RuntimeError("cleanup outage")
        return await super().delete_document(**kwargs)


@pytest.mark.asyncio
async def test_lost_lease_cannot_delete_same_operation_replacement_work():
    vector = PartialVectors()
    stack = _stack(settings(), vectors=VectorStoreRouter({"firestore": vector}))
    _, documents, jobs, _, _, processor, _ = stack
    doc = await queued(stack)
    original_upsert = vector.upsert
    async def steal_lease(**kwargs):
        await original_upsert(**kwargs)
        key = ("u1", doc.pending_job_id)
        jobs._jobs[key] = jobs._jobs[key].model_copy(update={"lease_expires_at": datetime.now(UTC)})
        assert await jobs.claim_job(user_id="u1", job_id=doc.pending_job_id)
    vector.upsert = steal_lease
    assert await processor.process(envelope(doc)) == "failed_permanent"
    assert await vector.query(user_id="u1", embedding=[1.0] * 768, top_k=10,
                              document_generations={doc.document_id: doc.pending_generation})
    current = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert current.operation_id == doc.operation_id and current.status == "processing"


@pytest.mark.asyncio
async def test_retirement_outage_keeps_reindex_ready_and_active_generation_available():
    vector = PartialVectors()
    stack = _stack(settings(), vectors=VectorStoreRouter({"firestore": vector}))
    blobs, documents, jobs, _, vectors, processor, service = stack
    doc = await queued(stack)
    await processor.process(envelope(doc))
    reindex = await service.reindex(user_id="u1", document_id=doc.document_id,
        request=DocumentReindexRequest(vector_backend="firestore"))
    original_delete = vector.delete_document
    async def fail_retirement(**kwargs):
        if kwargs.get("generation") == 1: raise RuntimeError("retirement outage")
        return await original_delete(**kwargs)
    vector.delete_document = fail_retirement
    assert await processor.process(envelope(reindex)) == "succeeded"
    ready = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert ready.status == "ready" and ready.generation == 2 and ready.cleanup_pending
    assert (await jobs.get_job(user_id="u1", job_id=reindex.pending_job_id)).status == "succeeded"
    vector.delete_document = original_delete
    reconciler = DocumentReconciler(documents=documents, jobs=jobs, queue=MemoryQueueClient(),
        document_jobs=service._document_jobs, settings=settings(), blobs=blobs, vectors=vectors)
    assert (await reconciler.run_all())["cleanup"] == 1
    newer = await service.reindex(user_id="u1", document_id=doc.document_id,
        request=DocumentReindexRequest(vector_backend="firestore"))
    assert newer.generation == 2 and newer.pending_generation == 3
    await processor._cleanup_aborted_generation(envelope(reindex), "firestore")
    assert await vector.query(user_id="u1", embedding=[1.0] * 768, top_k=10,
                              document_generations={doc.document_id: 2})


@pytest.mark.asyncio
async def test_terminal_reindex_failure_cleans_old_and_partial_vectors_and_retains_source():
    vector = PartialVectors()
    stack = _stack(settings(), vectors=VectorStoreRouter({"firestore": vector}))
    blobs, documents, _, _, _, processor, service = stack
    doc = await queued(stack)
    assert await processor.process(envelope(doc)) == "succeeded"
    reindex = await service.reindex(user_id="u1", document_id=doc.document_id, request=DocumentReindexRequest(vector_backend="firestore"))
    vector.failing = True
    assert await processor.process(envelope(reindex)) == "failed_permanent"
    failed = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert failed.status == "failed" and failed.chunk_count == 0 and not failed.cleanup_pending
    assert not vector._rows
    from app.services.document_ingest_processor import source_path
    assert await blobs.head(source_path("u1", doc.document_id))
    with pytest.raises(DocumentError, match="backend_required"):
        await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest())
    vector.failing = False
    retry = await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest(vector_backend="firestore"))
    assert retry.pending_generation > reindex.pending_generation
    assert await processor.process(envelope(retry)) == "succeeded"


@pytest.mark.asyncio
async def test_cleanup_failure_is_durable_and_reconciler_unblocks_retry():
    vector = PartialVectors()
    stack = _stack(settings(), parser=BrokenParser(permanent=False), vectors=VectorStoreRouter({"firestore": vector}))
    blobs, documents, jobs, _, vectors, processor, service = stack
    doc = await queued(stack)
    vector.cleanup_failing = True
    assert await processor.process(envelope(doc)) == "failed_permanent"
    failed = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert failed.cleanup_pending and failed.cleanup_targets
    with pytest.raises(DocumentError, match="cleanup_pending"):
        await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest())
    vector.cleanup_failing = False
    reconciler = DocumentReconciler(documents=documents, jobs=jobs, queue=MemoryQueueClient(),
        document_jobs=service._document_jobs, settings=settings(), blobs=blobs, vectors=vectors)
    assert (await reconciler.run_all())["cleanup"] == 1
    assert not (await documents.get_document(user_id="u1", document_id=doc.document_id)).cleanup_pending


@pytest.mark.asyncio
async def test_omitted_scope_is_empty_and_pending_generation_is_not_retrieved():
    stack = _stack(settings())
    blobs, documents, _, embeddings, vectors, processor, service = stack
    doc = await queued(stack)
    await processor.process(envelope(doc))
    reindex = await service.reindex(user_id="u1", document_id=doc.document_id, request=DocumentReindexRequest(vector_backend="firestore"))
    await vectors.upsert(backend="firestore", user_id="u1", records=[VectorRecord(
        chunk=DocumentChunk(chunk_id="pending", document_id=doc.document_id, ordinal=99, text="WRONG PENDING TEXT"),
        generation=reindex.pending_generation, embedding=await embeddings.embed_query("cats"))])
    rag = RagService(embeddings=embeddings, vectors=vectors, documents=documents, blobs=blobs, settings=settings())
    assert not (await rag.retrieve(user_id="u1", query="cats", rag=None)).documents_used
    result = await rag.retrieve(user_id="u1", query="cats", rag=RagOptions(document_ids=[doc.document_id]))
    assert result.documents_used and "WRONG PENDING TEXT" not in result.system_instruction
    assert all(citation.chunk_id != "pending" for citation in result.citations)


@pytest.mark.asyncio
async def test_deletion_conflicts_never_publish_an_unsaved_operation(monkeypatch):
    stack = _stack(settings())
    _, documents, _, _, _, _, service = stack
    doc = await queued(stack)
    calls = []
    async def conflict(**kwargs): calls.append(kwargs); return None
    monkeypatch.setattr(documents, "update_document", conflict)
    published_before = len(service._document_jobs._queue.published)
    with pytest.raises(DocumentError, match="document_conflict"):
        await service.delete_document(user_id="u1", document_id=doc.document_id)
    assert len(calls) == 3
    assert len(service._document_jobs._queue.published) == published_before


@pytest.mark.asyncio
async def test_interrupted_attempt_is_failed_and_reconciliation_never_reprocesses_it():
    import asyncio

    started = asyncio.Event()

    class InterruptedParser:
        calls = 0
        async def parse(self, **kwargs):
            self.calls += 1
            started.set()
            await asyncio.Event().wait()

    parser = InterruptedParser()
    stack = _stack(settings(), parser=parser)
    blobs, documents, jobs, _, vectors, processor, service = stack
    doc = await queued(stack)
    task = asyncio.create_task(processor.process(envelope(doc)))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    failed = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert failed.status == "failed" and failed.failure_retryable and not failed.cleanup_pending
    assert await processor.process(envelope(doc)) == "failed_permanent"
    assert parser.calls == 1
    reconciler = DocumentReconciler(documents=documents, jobs=jobs, queue=MemoryQueueClient(),
        document_jobs=service._document_jobs, settings=settings(), blobs=blobs, vectors=vectors)
    before = len(service._document_jobs._queue.published)
    await reconciler.run_all()
    assert len(service._document_jobs._queue.published) == before
    retried = await service.retry(user_id="u1", document_id=doc.document_id, request=DocumentRetryRequest())
    assert retried.pending_job_id != doc.pending_job_id
    assert (await jobs.get_job(user_id="u1", job_id=retried.pending_job_id)).attempts == 0
