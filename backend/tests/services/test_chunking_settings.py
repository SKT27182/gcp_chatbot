"""Library chunking, reusable parse artifacts, and durable rebuild recovery."""
import hashlib

import pytest
from pydantic import ValidationError

from app.providers.blob.memory import MemoryBlobStore
from app.providers.document_parser.layout_parser import _source_blocks
from app.providers.document_parser.local_text import LocalTextParser
from app.providers.embeddings.memory import MemoryEmbeddingClient
from app.schema import ChunkingSettings, DocumentChunk, DocumentError, DocumentRetryRequest, DocumentUploadRequest, ParsedDocument, RagSettingsUpdate
from app.services.configurable_chunking import chunk_parsed
from app.services.document_ingest_processor import source_path
from app.services.document_delete_processor import DocumentDeleteProcessor
from app.services.document_reconciler import DocumentReconciler
from app.services.parsed_content import cache_prefix, load_parsed, save_parsed
from tests.services.test_document_recovery import envelope, queued, settings
from tests.services.test_rag import _stack


def parsed(text, **kwargs):
    return ParsedDocument(chunks=[], blocks=[DocumentChunk(document_id="doc", chunk_id="raw", ordinal=0,
        text=text, page=1, heading_path=["Chapter"] )], **kwargs)


@pytest.mark.parametrize("values", [{"chunk_size": 63}, {"chunk_size": 4097},
    {"chunk_size": 64, "chunk_overlap": 64}, {"chunk_overlap": -1}, {"strategy": "unknown"}])
def test_invalid_chunking_is_rejected(values):
    with pytest.raises(ValidationError):
        ChunkingSettings(**values)


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["fixed", "recursive", "paragraph", "sentence", "semantic"])
async def test_strategies_preserve_content_and_bound_size(strategy):
    source = "\n\n".join(f"Paragraph {i}. " + "Some meaningful words. " * 20 for i in range(5))
    output = await chunk_parsed(parsed(source), ChunkingSettings(strategy=strategy, chunk_size=64, chunk_overlap=0),
        document_id="doc", embeddings=MemoryEmbeddingClient(dimensions=8), max_chunks=1000)
    # Splitting may normalize edge whitespace; it must never discard content.
    assert "".join("".join(c.text.split()) for c in output.chunks) == "".join(source.split())
    assert all(len(c.text) <= 256 and c.heading_path == ["Chapter"] and c.page == 1 for c in output.chunks)
    assert not output.truncated


@pytest.mark.asyncio
async def test_recursive_prefers_paragraph_and_sentence_prefers_sentences():
    source = "a" * 120 + ".\n\n" + "b" * 80 + ". " + "c" * 150
    recursive = await chunk_parsed(parsed(source), ChunkingSettings(chunk_size=64, chunk_overlap=0),
        document_id="doc", embeddings=MemoryEmbeddingClient(), max_chunks=1000)
    sentence = await chunk_parsed(parsed(source), ChunkingSettings(strategy="sentence", chunk_size=64, chunk_overlap=0),
        document_id="doc", embeddings=MemoryEmbeddingClient(), max_chunks=1000)
    assert recursive.chunks[0].text == "a" * 120 + "."
    assert sentence.chunks[0].text.endswith("b" * 80 + ".")


class TopicEmbeddings:
    async def embed_texts(self, texts):
        return [[1.0, 0.0] if "cats" in text else [0.0, 1.0] for text in texts]


@pytest.mark.asyncio
async def test_semantic_breaks_at_a_topic_change():
    cats = "cats " * 100 + ". "
    planets = "planets " * 100 + ". "
    output = await chunk_parsed(parsed(cats + planets), ChunkingSettings(strategy="semantic", chunk_size=512, chunk_overlap=0),
        document_id="doc", embeddings=TopicEmbeddings(), max_chunks=1000)
    assert len(output.chunks) == 2
    assert output.chunks[0].text == cats.strip()
    assert output.chunks[1].text == planets.strip()


@pytest.mark.asyncio
async def test_semantic_preserves_multiple_topic_boundaries_in_one_size_window():
    class DistinctTopics:
        async def embed_texts(self, texts):
            return [[float(topic in text) for topic in ["cats", "planets", "trees"]] for text in texts]
    topics = [word + " " + "details " * 40 + ". " for word in ["cats", "planets", "trees"]]
    output = await chunk_parsed(parsed("".join(topics)), ChunkingSettings(strategy="semantic", chunk_size=256, chunk_overlap=0),
        document_id="doc", embeddings=DistinctTopics(), max_chunks=1000)
    assert [c.text for c in output.chunks] == [topic.strip() for topic in topics]


@pytest.mark.asyncio
async def test_overlap_and_cap_do_not_allocate_unbounded_windows():
    text = "x" * 1_000_000
    output = await chunk_parsed(parsed(text), ChunkingSettings(strategy="fixed", chunk_size=64, chunk_overlap=63),
        document_id="doc", embeddings=MemoryEmbeddingClient(), max_chunks=1000)
    assert len(output.chunks) == 1000 and output.truncated and output.truncation_reason == "chunk_limit"
    assert output.chunks[0].text[-252:] == output.chunks[1].text[:252]


@pytest.mark.asyncio
async def test_large_chunk_keeps_full_indexed_page_count():
    output = await chunk_parsed(parsed("content spanning three pages", indexed_page_count=3),
        ChunkingSettings(chunk_size=4096), document_id="doc", embeddings=MemoryEmbeddingClient(), max_chunks=1000)
    assert len(output.chunks) == 1 and output.chunks[0].page == 1 and output.indexed_page_count == 3


@pytest.mark.asyncio
async def test_cache_preserves_raw_text_figures_and_mime_and_rejects_tampering():
    blobs = MemoryBlobStore()
    content = parsed("raw content")
    content.blocks.append(DocumentChunk(document_id="doc", chunk_id="figure", ordinal=1,
        kind="figure", text="Figure", image_path="temp/figure", page=1))
    content.figure_bytes = {"temp/figure": b"image"}
    content.figure_mime = {"temp/figure": "image/webp"}
    async def owner(): pass
    cached = await save_parsed(blobs, content, user_id="u", document_id="doc", checksum="abc",
        source="u/doc/source", check_owner=owner)
    loaded = await load_parsed(blobs, user_id="u", document_id="doc", checksum="abc")
    assert loaded == cached and not loaded.chunks and not loaded.figure_bytes
    image_path = loaded.blocks[1].image_path
    assert await blobs.download(image_path) == b"image" and loaded.figure_mime[image_path] == "image/webp"
    manifest = cache_prefix("u", "doc", "abc") + "/manifest.json"
    raw, mime = blobs.objects[manifest]
    blobs.objects[manifest] = (raw.replace(b'"checksum":"abc"', b'"checksum":"wrong"'), mime)
    with pytest.raises(DocumentError, match="parse_cache_invalid"):
        await load_parsed(blobs, user_id="u", document_id="doc", checksum="abc")


class CountingParser(LocalTextParser):
    def __init__(self): self.calls = 0
    async def parse(self, **kwargs):
        self.calls += 1
        return await super().parse(**kwargs)


async def large_upload(stack, suffix=""):
    blobs, _, _, _, _, _, service = stack
    text = ("A paragraph about cats. " * 50 + "\n\n") * 4 + suffix
    data = text.encode()
    upload = await service.start_upload(user_id="u1", request=DocumentUploadRequest(filename="cats.txt",
        mime_type="text/plain", size_bytes=len(data), checksum_sha256=hashlib.sha256(data).hexdigest()))
    await blobs.upload(source_path("u1", upload.document_id), data, content_type="text/plain")
    return await service.complete_upload(user_id="u1", document_id=upload.document_id)


def reconciler(stack):
    blobs, documents, jobs, _, vectors, _, service = stack
    return DocumentReconciler(documents=documents, jobs=jobs, queue=service._document_jobs._queue,
        document_jobs=service._document_jobs, settings=settings(), blobs=blobs, vectors=vectors)


@pytest.mark.asyncio
async def test_saved_settings_rebuild_cached_content_and_apply_to_future_uploads():
    parser = CountingParser()
    stack = _stack(settings(), parser=parser)
    _, documents, _, _, _, processor, service = stack
    first = await large_upload(stack)
    assert await processor.process(envelope(first)) == "succeeded"
    original = await documents.get_document(user_id="u1", document_id=first.document_id)
    saved = await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(
        strategy="fixed", chunk_size=64, chunk_overlap=0)))
    pending = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert pending.generation == original.generation and pending.pending_generation > original.generation
    assert saved.rebuild_pending
    assert await processor.process(envelope(pending)) == "succeeded"
    rebuilt = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert rebuilt.chunk_count > original.chunk_count and rebuilt.chunking_revision == saved.chunking_revision
    assert parser.calls == 1
    await reconciler(stack).run_all()
    assert not (await service.get_settings(user_id="u1")).rebuild_pending
    future = await large_upload(stack, "new upload")
    assert await processor.process(envelope(future)) == "succeeded"
    future = await documents.get_document(user_id="u1", document_id=future.document_id)
    assert future.chunking_revision == saved.chunking_revision and future.chunk_count > original.chunk_count
    assert parser.calls == 2


@pytest.mark.asyncio
async def test_durable_fanout_and_settings_change_during_processing_converge():
    stack = _stack(settings(), parser=CountingParser())
    _, documents, _, _, _, processor, service = stack
    first = await large_upload(stack)
    await processor.process(envelope(first))
    # Simulate an API crash after the settings transaction but before fanout.
    old = await documents.update_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(chunk_size=256)))
    await reconciler(stack).run_all()
    pending = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert pending.operation_type == "reindex_document"
    new = await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(chunk_size=128)))
    assert not await documents.finish_rebuild(user_id="u1", revision=old.chunking_revision)
    assert await processor.process(envelope(pending)) == "succeeded"
    await reconciler(stack).run_all()
    latest = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert latest.chunking_revision == new.chunking_revision
    assert not (await service.get_settings(user_id="u1")).rebuild_pending


@pytest.mark.asyncio
async def test_settings_changed_after_worker_snapshot_queue_one_followup_rebuild():
    class ChangingParser(CountingParser):
        async def parse(self, **kwargs):
            result = await super().parse(**kwargs)
            await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(chunk_size=128)))
            return result
    parser = ChangingParser()
    stack = _stack(settings(), parser=parser)
    _, documents, _, _, _, processor, service = stack
    doc = await large_upload(stack)
    await processor.process(envelope(doc))
    old = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert old.chunking_revision == 0 and (await service.get_settings(user_id="u1")).rebuild_pending
    assert (await reconciler(stack).run_all())["chunking_rebuild"] == 1
    reindex = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert await processor.process(envelope(reindex)) == "succeeded"
    await reconciler(stack).run_all()
    latest = await documents.get_document(user_id="u1", document_id=doc.document_id)
    assert latest.chunking_revision == 1 and latest.generation == 2 and parser.calls == 1
    assert not (await service.get_settings(user_id="u1")).rebuild_pending


@pytest.mark.asyncio
async def test_embedding_failure_preserves_parse_for_manual_retry_only():
    parser = CountingParser()
    stack = _stack(settings(), parser=parser)
    _, documents, _, embeddings, _, processor, service = stack
    first = await queued(stack)
    original = embeddings.embed_texts
    async def unavailable(*args, **kwargs): raise RuntimeError("provider outage")
    embeddings.embed_texts = unavailable
    assert await processor.process(envelope(first)) == "failed_permanent"
    failed = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert failed.failure_retryable and failed.parse_cache_version == 1 and parser.calls == 1
    await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(chunk_size=128)))
    await reconciler(stack).run_all()
    assert (await documents.get_document(user_id="u1", document_id=first.document_id)).status == "failed"
    embeddings.embed_texts = original
    retry = await service.retry(user_id="u1", document_id=first.document_id, request=DocumentRetryRequest())
    assert await processor.process(envelope(retry)) == "succeeded" and parser.calls == 1


@pytest.mark.asyncio
async def test_legacy_docs_are_not_rebuilt_and_other_users_are_unchanged():
    stack = _stack(settings())
    _, documents, _, _, _, processor, service = stack
    first = await queued(stack)
    await processor.process(envelope(first))
    await documents.update_document(user_id="u1", document_id=first.document_id, parse_cache_version=0)
    saved = await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(chunk_size=128)))
    latest = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert latest.status == "ready" and latest.generation == 1 and not saved.rebuild_pending
    assert (await service.get_settings(user_id="u2")).chunking == ChunkingSettings()


@pytest.mark.asyncio
async def test_missing_marked_cache_fails_without_reparsing_and_deletion_removes_cache():
    parser = CountingParser()
    stack = _stack(settings(), parser=parser)
    blobs, documents, jobs, _, vectors, processor, service = stack
    first = await queued(stack)
    await processor.process(envelope(first))
    prefix = cache_prefix("u1", first.document_id, first.checksum_sha256)
    manifest = prefix + "/manifest.json"
    assert await blobs.head(manifest)
    await blobs.delete(manifest)
    await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(chunk_size=128)))
    pending = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert await processor.process(envelope(pending)) == "failed_permanent"
    failed = await documents.get_document(user_id="u1", document_id=first.document_id)
    assert failed.error_code == "parse_cache_invalid" and not failed.failure_retryable and parser.calls == 1
    # All cache objects, including a late orphan figure, belong to document deletion.
    await blobs.upload(prefix + "/figures/late", b"image", content_type="image/png")
    deleting = await service.delete_document(user_id="u1", document_id=first.document_id)
    delete_processor = DocumentDeleteProcessor(jobs=jobs, documents=documents, blobs=blobs, vectors=vectors, settings=settings())
    deletion = envelope(deleting.model_copy(update={"pending_vector_backend": deleting.vector_backend,
        "pending_generation": deleting.generation}))
    assert await delete_processor.process(deletion) == "succeeded"
    assert not any(path.startswith(f"u1/{first.document_id}/") for path in blobs.objects)


def test_layout_blocks_preserve_hierarchy_tables_and_lists_from_real_sdk_types():
    from google.cloud.documentai_v1 import Document
    def text(value): return {"text_block": {"text": value, "type_": "paragraph"}}
    document = Document(document_layout={"blocks": [{"page_span": {"page_start": 3}, "text_block": {
        "text": "Section", "type_": "heading-1", "blocks": [text("Full source paragraph"),
            {"table_block": {"body_rows": [{"cells": [{"blocks": [text("Cell A")]}, {"blocks": [text("Cell B")]}]}]}},
            {"list_block": {"list_entries": [{"blocks": [text("Item")]}]}}]}}]})
    blocks = _source_blocks(document, "doc", [])
    assert [b.text for b in blocks] == ["Section", "Full source paragraph", "Cell A | Cell B", "Item"]
    assert all(b.page == 3 for b in blocks) and blocks[2].kind == "table"
    assert blocks[1].heading_path == ["Section"]
