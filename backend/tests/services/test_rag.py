"""Document API + ingest pipeline + RAG retrieval tests (memory adapters)."""

from __future__ import annotations

import hashlib
import io
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.auth.deps import get_current_user
from app.auth.models import AuthUser
from app.core.config import Settings
from app.main import create_app
from app.providers.blob.memory import MemoryBlobStore
from app.providers.document_parser.local_image import LocalImageParser
from app.providers.document_parser.local_text import LocalTextParser
from app.providers.document_parser.router import ParserRouter
from app.providers.document_store.memory import MemoryDocumentStore
from app.providers.embeddings.memory import MemoryEmbeddingClient
from app.providers.job_store.memory import MemoryJobStore
from app.providers.queue.memory import MemoryQueueClient
from app.providers.vector.memory import MemoryVectorStore
from app.providers.vector.router import VectorStoreRouter
from app.providers.vector.vertex import VertexVectorStore
from app.schema import (
    ChatMessage,
    ChatRequest,
    DocumentChunk,
    DocumentError,
    DocumentJobPayload,
    DocumentRecord,
    DocumentUploadRequest,
    JobEnvelope,
    ParsedDocument,
    RagOptions,
    RagSettings,
)
from app.services.chat_service import ChatService
from app.services.chunking import split_text
from app.services.document_ingest_processor import DocumentIngestProcessor, source_path
from app.services.document_job_service import DocumentJobService, ingest_job_id
from app.services.document_service import DocumentService
from app.services.rag_service import RagService
from app.services.title_job_service import TitleJobService


def _jpeg_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (2, 2), color="white").save(output, format="JPEG")
    return output.getvalue()

TEST_USER = AuthUser(uid="test-user-1", email="t@example.com")


class _FakeLayout:
    async def parse(self, **kwargs) -> ParsedDocument:
        document_id = kwargs["document_id"]
        return ParsedDocument(
            chunks=[
                DocumentChunk(
                    chunk_id=f"{document_id}:0000",
                    document_id=document_id,
                    ordinal=0,
                    kind="text",
                    text="Layout text about photosynthesis.",
                    page=1,
                ),
                DocumentChunk(
                    chunk_id=f"{document_id}:0001",
                    document_id=document_id,
                    ordinal=1,
                    kind="figure",
                    text="Figure on page 1",
                    page=1,
                    image_path="figures/1",
                ),
            ],
            page_count=1,
            figure_bytes={"figures/1": b"\x89PNG\r\n" + b"x" * 40},
            figure_mime={"figures/1": "image/png"},
        )


class _ProgressLayout:
    async def parse(self, **kwargs) -> ParsedDocument:
        on_progress = kwargs.get("on_progress")
        if on_progress is not None:
            await on_progress(1, 2)
            await on_progress(2, 2)
        document_id = kwargs["document_id"]
        return ParsedDocument(
            chunks=[
                DocumentChunk(
                    chunk_id=f"{document_id}:0000",
                    document_id=document_id,
                    ordinal=0,
                    kind="text",
                    text="Sliced PDF text about cats.",
                )
            ],
            page_count=2,
        )


class _RecordingDocumentStore(MemoryDocumentStore):
    def __init__(self) -> None:
        super().__init__()
        self.updates: list[tuple[str, int, int | None, int | None]] = []

    async def update_document(self, **kwargs):  # type: ignore[no-untyped-def]
        updated = await super().update_document(**kwargs)
        if updated is not None:
            self.updates.append(
                (updated.stage, updated.progress, updated.progress_current, updated.progress_total)
            )
        return updated


class _FakeLLM:
    def __init__(self) -> None:
        self.last_images = None
        self.last_system = None

    async def generate(self, messages, *, system_instruction=None, model=None, images=None) -> str:
        self.last_images = images
        self.last_system = system_instruction
        last_user = next(m.content for m in reversed(messages) if m.role == "user")
        if system_instruction:
            return f"grounded:{last_user} [1]"
        return f"grounded:{last_user}"

    async def generate_stream(self, messages, *, system_instruction=None, model=None, images=None):
        yield await self.generate(
            messages,
            system_instruction=system_instruction,
            model=model,
            images=images,
        )

    async def close(self) -> None:
        return None


class _FakeChatStore:
    def __init__(self) -> None:
        self._sessions: dict[str, list[ChatMessage]] = {}

    async def get_messages(self, session_id, *, limit, user_id=None):
        _ = user_id
        return self._sessions.get(session_id, [])[-limit:]

    async def append_messages(self, session_id, messages, *, user_id=None):
        _ = user_id
        self._sessions.setdefault(session_id, []).extend(messages)

    async def list_sessions(self, *, limit=50, user_id=None):
        return []

    async def delete_session(self, session_id, *, user_id=None):
        return self._sessions.pop(session_id, None) is not None

    async def update_session_title(self, session_id, title, *, user_id=None):
        return True


@pytest.fixture
def settings() -> Settings:
    return Settings(
        app_name="test",
        environment="test",
        litellm_model="vertex_ai/gemini-3.5-flash-lite",
        gcp_project_id="test",
        auth_disabled=True,
        jobs_enabled=True,
        documents_enabled=True,
        max_document_bytes=10 * 1024 * 1024,
        max_docs_per_user=25,
        max_user_bytes=100 * 1024 * 1024,
    )


def test_split_text_overlap() -> None:
    text = "word " * 800
    chunks = split_text(text, target_chars=200, overlap=40)
    assert len(chunks) > 1
    assert chunks[0]


def test_long_text_retains_content_beyond_previous_splitter_cap() -> None:
    # This is below the upload-size limit but requires over 800 default chunks.
    text = "x" * 1_650_000 + "FINAL_SECTION"
    chunks = split_text(text)
    assert 800 < len(chunks) <= Settings().max_chunks_per_doc
    assert chunks[-1].endswith("FINAL_SECTION")


def test_infer_mime_from_filename() -> None:
    from app.schema import infer_mime_type

    assert infer_mime_type("note.md", "application/octet-stream") == "text/markdown"
    assert infer_mime_type("shot.JPG", "") == "image/jpeg"
    assert infer_mime_type("doc.pdf", "application/pdf") == "application/pdf"


def _blank_pdf(pages: int) -> bytes:
    from io import BytesIO

    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_split_pdf_30_pages_is_two_docai_slices() -> None:
    from app.providers.document_parser.layout_parser import split_pdf_for_docai

    batches = split_pdf_for_docai(_blank_pdf(30), max_pages=15, max_bytes=20 * 1024 * 1024)
    assert [start for start, _ in batches] == [1, 16]
    from pypdf import PdfReader
    from io import BytesIO

    assert len(PdfReader(BytesIO(batches[0][1])).pages) == 15
    assert len(PdfReader(BytesIO(batches[1][1])).pages) == 15


def test_split_pdf_stops_at_byte_cap() -> None:
    from io import BytesIO

    from pypdf import PdfWriter

    from app.providers.document_parser.layout_parser import split_pdf_for_docai

    def pages_pdf(count: int) -> bytes:
        writer = PdfWriter()
        for _ in range(count):
            writer.add_blank_page(width=72, height=72)
        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue()

    one = pages_pdf(1)
    four = pages_pdf(4)
    assert len(four) > len(one)
    batches = split_pdf_for_docai(four, max_pages=15, max_bytes=len(one))
    assert [start for start, _ in batches] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_layout_parser_merges_batches_and_shifts_pages() -> None:
    from types import SimpleNamespace

    from app.providers.document_parser.layout_parser import LayoutParserAdapter

    class _FakeDocAi:
        def __init__(self) -> None:
            self.calls: list[int] = []

        async def process(self, *, mime_type, gcs_uri=None, data=None):
            self.calls.append(len(data or b""))
            chunk = SimpleNamespace(
                content=f"slice-{len(self.calls)}",
                page_span=SimpleNamespace(page_start=1),
                source_block_ids=[],
            )
            return SimpleNamespace(
                chunked_document=SimpleNamespace(chunks=[chunk]),
                pages=[],
            )

    fake = _FakeDocAi()
    adapter = LayoutParserAdapter(Settings(app_name="t", environment="test"), client=fake)
    parsed = await adapter.parse(
        data=_blank_pdf(30),
        mime_type="application/pdf",
        filename="big.pdf",
        document_id="d30",
        source_uri="gs://b/u/d30/source",
        source_path="u/d30/source",
    )
    assert len(fake.calls) == 2
    assert [c.page for c in parsed.chunks] == [1, 16]
    assert [c.text for c in parsed.chunks] == ["slice-1", "slice-2"]
    assert parsed.chunks[1].chunk_id == "d30:0001"
    assert parsed.page_count == 30


@pytest.mark.asyncio
async def test_layout_parser_truncates_over_page_cap() -> None:
    from types import SimpleNamespace

    from app.providers.document_parser.layout_parser import LayoutParserAdapter

    class _FakeDocAi:
        def __init__(self) -> None:
            self.calls = 0

        async def process(self, *, mime_type, gcs_uri=None, data=None):
            _ = mime_type, gcs_uri, data
            self.calls += 1
            chunk = SimpleNamespace(
                content=f"slice-{self.calls}",
                page_span=SimpleNamespace(page_start=1),
                source_block_ids=[],
            )
            return SimpleNamespace(
                chunked_document=SimpleNamespace(chunks=[chunk]),
                pages=[],
            )

    fake = _FakeDocAi()
    adapter = LayoutParserAdapter(
        Settings(app_name="t", environment="test", max_pdf_total_pages=20),
        client=fake,
    )
    parsed = await adapter.parse(
        data=_blank_pdf(45),
        mime_type="application/pdf",
        filename="huge.pdf",
        document_id="d45",
        source_uri="gs://b/u/d45/source",
        source_path="u/d45/source",
    )
    # 20-page cap → two 15-page DocAI slices, not a too_many_pages failure.
    assert fake.calls == 2
    assert parsed.page_count == 20
    assert [c.text for c in parsed.chunks] == ["slice-1", "slice-2"]


@pytest.mark.asyncio
async def test_local_image_parser_one_figure_chunk() -> None:
    parser = LocalImageParser()
    parsed = await parser.parse(
        data=_jpeg_bytes(),
        mime_type="image/jpeg",
        filename="shot.jpg",
        document_id="d1",
        source_uri="gs://b/u/d1/source",
        source_path="u/d1/source",
    )
    assert len(parsed.chunks) == 1
    assert parsed.chunks[0].kind == "figure"
    assert parsed.chunks[0].image_path == "u/d1/source"


@pytest.mark.asyncio
async def test_local_text_parser_markdown() -> None:
    parser = LocalTextParser()
    parsed = await parser.parse(
        data=b"# Hello\n\nThis is a note about cats.",
        mime_type="text/markdown",
        filename="note.md",
        document_id="d2",
        source_uri="gs://b/u/d2/source",
        source_path="u/d2/source",
    )
    assert parsed.chunks[0].kind == "text"
    assert "cats" in parsed.chunks[0].text


@pytest.mark.asyncio
async def test_vector_router_refuses_vertex_when_missing() -> None:
    router = VectorStoreRouter({"firestore": MemoryVectorStore()})
    assert router.available() == ["firestore"]
    with pytest.raises(DocumentError) as exc:
        router.get("vertex")
    assert exc.value.code == "backend_unavailable"


@pytest.mark.asyncio
async def test_vertex_adapter_uses_fake_client() -> None:
    class _FakeClient:
        def __init__(self) -> None:
            self.upserts: list = []

        async def upsert_datapoints(self, datapoints):
            self.upserts.extend(datapoints)

        async def remove_datapoints(self, datapoint_ids):
            return None

        async def find_neighbors(self, *, embedding, top_k, restricts):
            assert any(r["namespace"] == "uid" for r in restricts)
            return [
                {
                    "datapoint_id": "d1:0000",
                    "distance": 0.1,
                    "metadata": {
                        "document_id": "d1",
                        "ordinal": 0,
                        "kind": "text",
                        "text": "hello",
                        "filename": "a.md",
                    },
                }
            ]

    settings = Settings(app_name="t", environment="test", gcp_project_id="p", embedding_dimensions=8)
    fake = _FakeClient()
    store = VertexVectorStore(settings, client=fake)
    from app.providers.vector.base import VectorRecord
    from app.schema import DocumentChunk

    await store.upsert(
        user_id="u1",
        records=[
            VectorRecord(
                chunk=DocumentChunk(
                    chunk_id="d1:0000",
                    document_id="d1",
                    ordinal=0,
                    kind="text",
                    text="hello",
                ),
                embedding=[0.1] * 8,
                filename="a.md",
            )
        ],
    )
    assert fake.upserts[0]["restricts"] == [
        {"namespace": "uid", "allow_list": ["u1"]},
        {"namespace": "document_id", "allow_list": ["d1"]},
        {"namespace": "generation", "allow_list": ["1"]},
    ]
    hits = await store.query(user_id="u1", embedding=[0.1] * 8, top_k=4)
    assert hits[0].document_id == "d1"
    assert fake.upserts[0]["datapoint_id"] == "u1:d1:0000"
    assert hits[0].score == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_ingest_markdown_then_retrieve(settings: Settings) -> None:
    blobs = MemoryBlobStore()
    documents = MemoryDocumentStore()
    jobs = MemoryJobStore()
    embeddings = MemoryEmbeddingClient()
    vectors = VectorStoreRouter({"firestore": MemoryVectorStore()})
    parser = ParserRouter(layout=_FakeLayout(), text=LocalTextParser(), image=LocalImageParser())
    processor = DocumentIngestProcessor(
        jobs=jobs,
        documents=documents,
        blobs=blobs,
        parser=parser,
        embeddings=embeddings,
        vectors=vectors,
        settings=settings,
    )
    service = DocumentService(
        documents=documents,
        blobs=blobs,
        jobs=jobs,
        vectors=vectors,
        document_jobs=DocumentJobService(queue=MemoryQueueClient(), jobs=jobs),
        settings=settings,
    )

    payload = b"# Cats\n\nCats sleep in the sun."
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=__import__("app.schema", fromlist=["DocumentUploadRequest"]).DocumentUploadRequest(
            filename="cats.md",
            mime_type="text/markdown",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    path = source_path("u1", upload.document_id)
    await blobs.upload(path, payload, content_type="text/markdown")
    record = await service.complete_upload(user_id="u1", document_id=upload.document_id)
    assert record.status == "queued"

    envelope = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id, vector_backend="firestore"),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(envelope) == "succeeded"
    ready = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert ready is not None
    assert ready.status == "ready"
    assert ready.chunk_count >= 1

    rag = RagService(
        embeddings=embeddings,
        vectors=vectors,
        documents=documents,
        blobs=blobs,
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="Where do cats sleep?",
        rag=RagOptions(enabled=True, backend="firestore", document_ids=[upload.document_id]),
    )
    assert result.documents_used is True
    assert result.citations


@pytest.mark.asyncio
async def test_ingest_writes_stage_progress(settings: Settings) -> None:
    blobs = MemoryBlobStore()
    documents = _RecordingDocumentStore()
    jobs = MemoryJobStore()
    embeddings = MemoryEmbeddingClient()
    vectors = VectorStoreRouter({"firestore": MemoryVectorStore()})
    parser = ParserRouter(layout=_ProgressLayout(), text=LocalTextParser(), image=LocalImageParser())
    processor = DocumentIngestProcessor(
        jobs=jobs,
        documents=documents,
        blobs=blobs,
        parser=parser,
        embeddings=embeddings,
        vectors=vectors,
        settings=settings,
    )
    service = DocumentService(
        documents=documents,
        blobs=blobs,
        jobs=jobs,
        vectors=vectors,
        document_jobs=DocumentJobService(queue=MemoryQueueClient(), jobs=jobs),
        settings=settings,
    )
    payload = b"%PDF-1.4 fake"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="cats.pdf",
            mime_type="application/pdf",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="application/pdf")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    envelope = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id, vector_backend="firestore"),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(envelope) == "succeeded"
    stages = [stage for stage, _progress, _cur, _total in documents.updates]
    assert stages[0] == "queued"
    assert "parsing" in stages
    assert "embedding" in stages
    assert "indexing" in stages
    assert stages[-1] == "ready"
    parse_slices = [
        item for item in documents.updates if item[0] == "parsing" and item[3] == 2
    ]
    assert parse_slices
    assert parse_slices[-1][2] == 2
    ready = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert ready is not None
    assert ready.stage == "ready"
    assert ready.progress == 100


@pytest.mark.asyncio
async def test_retrieve_honors_document_ids() -> None:
    from app.providers.vector.base import VectorRecord

    store = MemoryVectorStore()
    keep = DocumentChunk(
        chunk_id="keep:0000",
        document_id="keep",
        ordinal=0,
        kind="text",
        text="keep me",
    )
    drop = DocumentChunk(
        chunk_id="drop:0000",
        document_id="drop",
        ordinal=0,
        kind="text",
        text="drop me",
    )
    await store.upsert(
        user_id="u1",
        records=[
            VectorRecord(chunk=keep, embedding=[1.0, 0.0], filename="a.md"),
            VectorRecord(chunk=drop, embedding=[0.9, 0.0], filename="b.md"),
        ],
    )
    hits = await store.query(
        user_id="u1",
        embedding=[1.0, 0.0],
        top_k=4,
        document_ids=["keep"],
    )
    assert [hit.document_id for hit in hits] == ["keep"]


@pytest.mark.asyncio
async def test_ingest_jpeg_sends_image_to_chat(settings: Settings) -> None:
    blobs = MemoryBlobStore()
    documents = MemoryDocumentStore()
    jobs = MemoryJobStore()
    embeddings = MemoryEmbeddingClient()
    vectors = VectorStoreRouter({"firestore": MemoryVectorStore()})
    parser = ParserRouter(layout=_FakeLayout(), text=LocalTextParser(), image=LocalImageParser())
    processor = DocumentIngestProcessor(
        jobs=jobs,
        documents=documents,
        blobs=blobs,
        parser=parser,
        embeddings=embeddings,
        vectors=vectors,
        settings=settings,
    )
    from app.schema import DocumentUploadRequest

    service = DocumentService(
        documents=documents,
        blobs=blobs,
        jobs=jobs,
        vectors=vectors,
        document_jobs=DocumentJobService(queue=MemoryQueueClient(), jobs=jobs),
        settings=settings,
    )
    payload = _jpeg_bytes()
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="photo.jpg",
            mime_type="image/jpeg",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="image/jpeg")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    envelope = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(envelope) == "succeeded"

    rag = RagService(
        embeddings=embeddings,
        vectors=vectors,
        documents=documents,
        blobs=blobs,
        settings=settings,
    )
    llm = _FakeLLM()
    chat = ChatService(
        llm=llm,
        store=_FakeChatStore(),
        settings=settings,
        title_jobs=TitleJobService(queue=MemoryQueueClient(), jobs=jobs),
        rag=rag,
    )
    response = await chat.chat(
        ChatRequest(message="What is in the photo?", rag=RagOptions(enabled=True, document_ids=[upload.document_id])),
        user_id="u1",
    )
    assert response.documents_used is True
    assert response.citations[0].kind == "figure"
    assert llm.last_images
    assert llm.last_images[0].mime_type == "image/jpeg"


@pytest.mark.asyncio
async def test_ingest_rejects_unavailable_vertex(settings: Settings) -> None:
    blobs = MemoryBlobStore()
    documents = MemoryDocumentStore()
    jobs = MemoryJobStore()
    from app.schema import DocumentUploadRequest

    service = DocumentService(
        documents=documents,
        blobs=blobs,
        jobs=jobs,
        vectors=VectorStoreRouter({"firestore": MemoryVectorStore()}),
        document_jobs=DocumentJobService(queue=MemoryQueueClient(), jobs=jobs),
        settings=settings,
    )
    payload = b"hello"
    checksum = hashlib.sha256(payload).hexdigest()
    with pytest.raises(DocumentError) as exc:
        await service.start_upload(
            user_id="u1",
            request=DocumentUploadRequest(
                filename="a.md",
                mime_type="text/markdown",
                size_bytes=len(payload),
                checksum_sha256=checksum,
                vector_backend="vertex",
            ),
        )
    assert exc.value.code == "backend_unavailable"


def test_document_api_backends_omit_vertex(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        app_name="test",
        environment="test",
        litellm_model="vertex_ai/gemini-3.5-flash-lite",
        gcp_project_id="",
        auth_disabled=True,
        jobs_enabled=False,
        documents_enabled=True,
        pubsub_topic="chat-jobs",
        document_pubsub_topic="document-jobs",
    )
    monkeypatch.setattr("app.main.create_llm_client", lambda _s: _FakeLLM())
    monkeypatch.setattr("app.main.create_chat_store", lambda _s: _FakeChatStore())

    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: TEST_USER
    with TestClient(app) as client:
        response = client.get("/rag/backends")
        assert response.status_code == 200
        body = response.json()
        ids = [b["id"] for b in body["backends"]]
        assert ids == ["firestore"]
        assert body["default"] == "firestore"


def _documents_app(monkeypatch: pytest.MonkeyPatch):
    settings = Settings(
        app_name="test",
        environment="test",
        litellm_model="vertex_ai/gemini-3.5-flash-lite",
        gcp_project_id="",
        auth_disabled=True,
        jobs_enabled=False,
        documents_enabled=True,
        pubsub_topic="chat-jobs",
        document_pubsub_topic="document-jobs",
    )
    monkeypatch.setattr("app.main.create_llm_client", lambda _s: _FakeLLM())
    monkeypatch.setattr("app.main.create_chat_store", lambda _s: _FakeChatStore())
    app = create_app(settings)
    app.dependency_overrides[get_current_user] = lambda: TEST_USER
    return app


def test_document_file_signed_get(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _documents_app(monkeypatch)
    with TestClient(app) as client:
        payload = b"# note\n"
        checksum = hashlib.sha256(payload).hexdigest()
        started = client.post(
            "/documents/uploads",
            json={
                "filename": "note.md",
                "mime_type": "text/markdown",
                "size_bytes": len(payload),
                "checksum_sha256": checksum,
            },
        )
        assert started.status_code == 200
        document_id = started.json()["document_id"]
        path = f"{TEST_USER.uid}/{document_id}/source"
        blobs = app.state.document_service._blobs
        assert isinstance(blobs, MemoryBlobStore)
        blobs.objects[path] = (payload, "text/markdown")

        complete = client.post(f"/documents/{document_id}/complete", json={})
        assert complete.status_code == 200
        assert complete.json()["stage"] == "queued"
        assert complete.json()["progress"] == 0

        inline = client.get(f"/documents/{document_id}/file?disposition=inline")
        assert inline.status_code == 200
        body = inline.json()
        assert body["url"] == f"memory://get/{path}"
        assert body["filename"] == "note.md"
        assert body["mime_type"] == "text/markdown"
        assert body["expires_in_seconds"] > 0

        attachment = client.get(f"/documents/{document_id}/file?disposition=attachment")
        assert attachment.status_code == 200
        assert attachment.json()["url"] == f"memory://get/{path}"


def test_document_events_sse_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    async def _disconnected(_self) -> bool:
        nonlocal calls
        calls += 1
        return calls > 1

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", _disconnected)
    app = _documents_app(monkeypatch)
    with TestClient(app) as client:
        with client.stream("GET", "/documents/events") as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            buf = "".join(response.iter_text())
    assert '"type": "snapshot"' in buf
    assert '"documents":' in buf


class _MissingIndexStore:
    backend = "firestore"

    async def upsert(self, *, user_id, records) -> None:
        _ = user_id, records

    async def delete_document(self, *, user_id, document_id) -> int:
        _ = user_id, document_id
        return 0

    async def query(self, *, user_id, embedding, top_k, document_ids=None, document_generations=None):
        _ = user_id, embedding, top_k, document_ids
        raise RuntimeError("Missing vector index configuration")


@pytest.mark.asyncio
async def test_retrieve_index_error_does_not_raise(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    await _seed_ready(documents)
    rag = RagService(
        embeddings=MemoryEmbeddingClient(),
        vectors=VectorStoreRouter({"firestore": _MissingIndexStore()}),
        documents=documents,
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="Hi",
        rag=RagOptions(enabled=True, backend="firestore"),
    )
    assert result.documents_used is False
    assert result.citations == []


@pytest.mark.asyncio
async def test_chat_stream_survives_missing_vector_index(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    await _seed_ready(documents)
    chat = ChatService(
        llm=_FakeLLM(),
        store=_FakeChatStore(),
        settings=settings,
        rag=RagService(
            embeddings=MemoryEmbeddingClient(),
            vectors=VectorStoreRouter({"firestore": _MissingIndexStore()}),
            documents=documents,
            blobs=MemoryBlobStore(),
            settings=settings,
        ),
    )
    events: list[str] = []
    async for chunk in chat.chat_stream(
        ChatRequest(message="Hi", rag=RagOptions(enabled=True)),
        user_id="u1",
    ):
        events.append(chunk)
    body = "".join(events)
    assert '"type": "token"' in body or '"type":"token"' in body
    assert '"type": "done"' in body or '"type":"done"' in body
    assert "Failed to stream chat reply" not in body
    assert "grounded:Hi" in body


def test_litellm_attaches_image_parts() -> None:
    from app.providers.llm.litellm_client import LiteLLMClient
    from app.schema import ImagePart

    client = LiteLLMClient(
        Settings(
            litellm_model="vertex_ai/gemini-3.5-flash-lite",
            gcp_project_id="proj-1",
            environment="test",
        )
    )
    payload = client._build_payload(
        [ChatMessage(role="user", content="see this")],
        images=[ImagePart(data=b"abc", mime_type="image/png")],
    )
    content = payload[-1]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    assert "base64," in content[1]["image_url"]["url"]


class _CountingEmbeddings(MemoryEmbeddingClient):
    def __init__(self) -> None:
        super().__init__()
        self.query_calls = 0
        self.text_calls: list[int] = []

    async def embed_query(self, text: str) -> list[float]:
        self.query_calls += 1
        return await super().embed_query(text)

    async def embed_texts(self, texts: list[str], *, task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        self.text_calls.append(len(texts))
        return await super().embed_texts(texts, task_type=task_type)


class _CountingBlobs(MemoryBlobStore):
    def __init__(self) -> None:
        super().__init__()
        self.downloads = 0

    async def download(self, path: str) -> bytes:
        self.downloads += 1
        return await super().download(path)


class _UpsertProbe:
    backend = "firestore"

    def __init__(self) -> None:
        self.upserts = 0
        self.inner = MemoryVectorStore()

    async def upsert(self, *, user_id, records) -> None:
        self.upserts += 1
        await self.inner.upsert(user_id=user_id, records=records)

    async def delete_document(self, *, user_id, document_id, generation=None) -> int:
        return await self.inner.delete_document(
            user_id=user_id, document_id=document_id, generation=generation
        )

    async def query(self, *, user_id, embedding, top_k, document_ids=None, document_generations=None):
        return await self.inner.query(
            user_id=user_id,
            embedding=embedding,
            top_k=top_k,
            document_ids=document_ids,
            document_generations=document_generations,
        )


async def _seed_ready(
    documents: MemoryDocumentStore,
    *,
    user_id: str = "u1",
    document_id: str = "d1",
) -> None:
    now = datetime.now(UTC)
    await documents.create_document(
        DocumentRecord(
            document_id=document_id,
            user_id=user_id,
            filename="a.md",
            mime_type="text/markdown",
            size_bytes=10,
            checksum_sha256="a" * 64,
            status="ready",
            source_uri="gs://b/x",
            created_at=now,
            updated_at=now,
        )
    )


def _stack(settings: Settings, **overrides: object):
    blobs = overrides.get("blobs") or MemoryBlobStore()
    documents = overrides.get("documents") or MemoryDocumentStore()
    jobs = overrides.get("jobs") or MemoryJobStore()
    embeddings = overrides.get("embeddings") or MemoryEmbeddingClient()
    vectors = overrides.get("vectors") or VectorStoreRouter({"firestore": MemoryVectorStore()})
    parser = overrides.get("parser") or ParserRouter(
        layout=_FakeLayout(),
        text=LocalTextParser(),
        image=LocalImageParser(),
    )
    processor = DocumentIngestProcessor(
        jobs=jobs,
        documents=documents,
        blobs=blobs,
        parser=parser,
        embeddings=embeddings,
        vectors=vectors,
        settings=settings,
    )
    service = DocumentService(
        documents=documents,
        blobs=blobs,
        jobs=jobs,
        vectors=vectors,
        document_jobs=DocumentJobService(queue=MemoryQueueClient(), jobs=jobs),
        settings=settings,
    )
    return blobs, documents, jobs, embeddings, vectors, processor, service


@pytest.mark.asyncio
async def test_retrieve_skips_embed_when_library_empty(settings: Settings) -> None:
    embeddings = _CountingEmbeddings()
    rag = RagService(
        embeddings=embeddings,
        vectors=VectorStoreRouter({"firestore": MemoryVectorStore()}),
        documents=MemoryDocumentStore(),
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="Hi",
        rag=RagOptions(enabled=True, backend="firestore"),
    )
    assert result.documents_used is False
    assert embeddings.query_calls == 0


@pytest.mark.asyncio
async def test_retrieve_skips_embed_when_document_ids_empty(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    await _seed_ready(documents)
    embeddings = _CountingEmbeddings()
    rag = RagService(
        embeddings=embeddings,
        vectors=VectorStoreRouter({"firestore": MemoryVectorStore()}),
        documents=documents,
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="Hi",
        rag=RagOptions(enabled=True, backend="firestore", document_ids=[]),
    )
    assert result.documents_used is False
    assert embeddings.query_calls == 0


@pytest.mark.asyncio
async def test_retrieve_skips_embed_when_selection_not_ready(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    now = datetime.now(UTC)
    await documents.create_document(
        DocumentRecord(
            document_id="queued",
            user_id="u1",
            filename="a.md",
            mime_type="text/markdown",
            size_bytes=10,
            checksum_sha256="a" * 64,
            status="queued",
            source_uri="gs://b/x",
            created_at=now,
            updated_at=now,
        )
    )
    embeddings = _CountingEmbeddings()
    rag = RagService(
        embeddings=embeddings,
        vectors=VectorStoreRouter({"firestore": MemoryVectorStore()}),
        documents=documents,
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="Hi",
        rag=RagOptions(enabled=True, backend="firestore", document_ids=["queued"]),
    )
    assert result.documents_used is False
    assert embeddings.query_calls == 0


@pytest.mark.asyncio
async def test_retrieve_embeds_when_ready_selection(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    await _seed_ready(documents)
    embeddings = _CountingEmbeddings()
    store = MemoryVectorStore()
    from app.providers.vector.base import VectorRecord

    chunk = DocumentChunk(
        chunk_id="d1:0000",
        document_id="d1",
        ordinal=0,
        kind="text",
        text="cats sleep",
    )
    vector = (await embeddings.embed_texts(["cats sleep"]))[0]
    embeddings.query_calls = 0
    embeddings.text_calls.clear()
    await store.upsert(
        user_id="u1",
        records=[VectorRecord(chunk=chunk, embedding=vector, filename="a.md")],
    )
    rag = RagService(
        embeddings=embeddings,
        vectors=VectorStoreRouter({"firestore": store}),
        documents=documents,
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="cats",
        rag=RagOptions(enabled=True, backend="firestore", document_ids=["d1"]),
    )
    assert embeddings.query_calls == 1
    assert result.documents_used is True


@pytest.mark.asyncio
async def test_retrieve_falls_back_to_firestore_when_vertex_unavailable(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    await documents.put_settings(
        user_id="u1",
        settings=RagSettings(enabled=True, default_backend="vertex"),
    )
    await _seed_ready(documents)
    embeddings = MemoryEmbeddingClient()
    store = MemoryVectorStore()
    from app.providers.vector.base import VectorRecord

    chunk = DocumentChunk(
        chunk_id="d1:0000",
        document_id="d1",
        ordinal=0,
        kind="text",
        text="hello from firestore",
    )
    vector = (await embeddings.embed_texts(["hello from firestore"]))[0]
    await store.upsert(
        user_id="u1",
        records=[VectorRecord(chunk=chunk, embedding=vector, filename="a.md")],
    )
    rag = RagService(
        embeddings=embeddings,
        vectors=VectorStoreRouter({"firestore": store}),
        documents=documents,
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    result = await rag.retrieve(
        user_id="u1",
        query="hello",
        rag=RagOptions(enabled=True, backend="vertex", document_ids=["d1"]),
    )
    assert result.documents_used is True


@pytest.mark.asyncio
async def test_ingest_pdf_figure_uses_png_mime(settings: Settings) -> None:
    blobs, documents, jobs, embeddings, vectors, processor, service = _stack(settings)
    payload = b"%PDF-1.4 fake-pdf"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="paper.pdf",
            mime_type="application/pdf",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="application/pdf")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    envelope = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(envelope) == "succeeded"
    rag = RagService(
        embeddings=embeddings,
        vectors=vectors,
        documents=documents,
        blobs=blobs,
        settings=settings,
    )
    llm = _FakeLLM()
    chat = ChatService(
        llm=llm,
        store=_FakeChatStore(),
        settings=settings,
        title_jobs=TitleJobService(queue=MemoryQueueClient(), jobs=jobs),
        rag=rag,
    )
    response = await chat.chat(
        ChatRequest(message="What is in the figure?", rag=RagOptions(enabled=True, document_ids=[upload.document_id])),
        user_id="u1",
    )
    assert response.documents_used is True
    assert response.citations
    assert llm.last_images
    assert llm.last_images[0].mime_type == "image/png"


@pytest.mark.asyncio
async def test_layout_parser_503_is_transient() -> None:
    from app.providers.document_parser.layout_parser import LayoutParserAdapter

    class _Boom:
        async def process(self, *, mime_type, gcs_uri=None, data=None):
            _ = mime_type, gcs_uri, data
            exc = RuntimeError("unavailable")
            exc.code = 503  # type: ignore[attr-defined]
            raise exc

    adapter = LayoutParserAdapter(Settings(app_name="t", environment="test"), client=_Boom())
    with pytest.raises(DocumentError) as err:
        await adapter.parse(
            data=_blank_pdf(1),
            mime_type="application/pdf",
            filename="a.pdf",
            document_id="d1",
            source_uri="gs://b/u/d1/source",
            source_path="u/d1/source",
        )
    assert err.value.code == "parse_unavailable"
    assert err.value.permanent is False


@pytest.mark.asyncio
async def test_complete_upload_does_not_download(settings: Settings) -> None:
    blobs = _CountingBlobs()
    _, _, _, _, _, _, service = _stack(settings, blobs=blobs)
    payload = b"# note\n"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="note.md",
            mime_type="text/markdown",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    blobs.downloads = 0
    record = await service.complete_upload(user_id="u1", document_id=upload.document_id)
    assert record.status == "queued"
    assert blobs.downloads == 0


@pytest.mark.asyncio
async def test_complete_upload_over_quota(settings: Settings) -> None:
    tight = settings.model_copy(update={"max_user_bytes": 100})
    blobs, _, _, _, _, _, service = _stack(tight)
    payload = b"x" * 200
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="note.md",
            mime_type="text/markdown",
            size_bytes=10,
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    with pytest.raises(DocumentError) as err:
        await service.complete_upload(user_id="u1", document_id=upload.document_id)
    assert err.value.code == "quota_exceeded"


@pytest.mark.asyncio
async def test_complete_upload_on_ready_stays_ready(settings: Settings) -> None:
    blobs, documents, jobs, _, _, processor, service = _stack(settings)
    payload = b"# Cats\n\nCats sleep."
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="cats.md",
            mime_type="text/markdown",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    envelope = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(envelope) == "succeeded"
    again = await service.complete_upload(user_id="u1", document_id=upload.document_id)
    assert again.status == "ready"
    ready = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert ready is not None
    assert ready.status == "ready"
    _ = jobs


@pytest.mark.asyncio
async def test_ingest_aborts_when_deleted_mid_parse(settings: Settings) -> None:
    documents = MemoryDocumentStore()
    probe = _UpsertProbe()

    class _DeleteDuringParse:
        async def parse(self, **kwargs):
            document_id = kwargs["document_id"]
            await documents.update_document(
                user_id="u1",
                document_id=document_id,
                status="deleting",
            )
            on_progress = kwargs.get("on_progress")
            if on_progress is not None:
                await on_progress(1, 2)
            raise AssertionError("parse continued after delete")

    blobs, _, jobs, _, _, processor, service = _stack(
        settings,
        documents=documents,
        vectors=VectorStoreRouter({"firestore": probe}),
        parser=ParserRouter(layout=_DeleteDuringParse(), text=LocalTextParser(), image=LocalImageParser()),
    )
    payload = b"%PDF-1.4 x"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="cats.pdf",
            mime_type="application/pdf",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="application/pdf")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    envelope = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(envelope) == "failed_permanent"
    assert probe.upserts == 0
    latest = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert latest is not None
    assert latest.status == "deleting"
    _ = jobs


@pytest.mark.asyncio
async def test_rechunk_retires_old_ordinals_without_reparsing(settings: Settings) -> None:
    from app.schema import ChunkingSettings, RagSettingsUpdate
    from tests.services.test_document_recovery import envelope

    class _NChunks:
        def __init__(self) -> None:
            self.n = 3
            self.calls = 0

        async def parse(self, **kwargs) -> ParsedDocument:
            self.calls += 1
            document_id = kwargs["document_id"]
            return ParsedDocument(
                chunks=[
                    DocumentChunk(
                        chunk_id=f"{document_id}:{i:04d}",
                        document_id=document_id,
                        ordinal=i,
                        kind="text",
                        text=(f"chunk number {i} unique text for embedding. " * 10),
                    )
                    for i in range(self.n)
                ]
            )

    layout = _NChunks()
    store = MemoryVectorStore()
    blobs, documents, _, _, _, processor, service = _stack(
        settings,
        vectors=VectorStoreRouter({"firestore": store}),
        parser=ParserRouter(layout=layout, text=LocalTextParser(), image=LocalImageParser()),
    )
    await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(
        strategy="fixed", chunk_size=64, chunk_overlap=0)))
    payload = b"%PDF-1.4 x"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="cats.pdf",
            mime_type="application/pdf",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="application/pdf")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    doc = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert await processor.process(envelope(doc)) == "succeeded"
    first = await store.query(user_id="u1", embedding=[1.0] * 768, top_k=10)
    assert len(first) > 1
    await service.put_settings(user_id="u1", update=RagSettingsUpdate(chunking=ChunkingSettings(
        strategy="fixed", chunk_size=4096, chunk_overlap=0)))
    reindex = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert reindex.pending_generation == 2
    assert await processor.process(envelope(reindex)) == "succeeded"
    ids = {record.chunk.chunk_id for record in store._rows.values()}
    assert ids == {f"{upload.document_id}:2:0000"}
    assert layout.calls == 1


@pytest.mark.asyncio
async def test_stale_uploading_rows_are_swept(settings: Settings) -> None:
    blobs, documents, _, _, _, _, service = _stack(settings)
    now = datetime.now(UTC)
    old = now - timedelta(seconds=settings.signed_url_ttl_seconds + 60)
    await documents.create_document(
        DocumentRecord(
            document_id="stale",
            user_id="u1",
            filename="gone.md",
            mime_type="text/markdown",
            size_bytes=12,
            checksum_sha256="b" * 64,
            status="uploading",
            source_uri="gs://b/u1/stale/source",
            created_at=old,
            updated_at=old,
        )
    )
    await blobs.upload("u1/stale/source", b"hello world!", content_type="text/markdown")
    listed = await service.list_documents(user_id="u1")
    assert any(doc.document_id == "stale" for doc in listed)
    from app.services.document_job_service import DocumentJobService
    from app.services.document_reconciler import DocumentReconciler
    from app.providers.queue.memory import MemoryQueueClient
    from app.providers.job_store.memory import MemoryJobStore

    jobs = MemoryJobStore()
    reconciler = DocumentReconciler(
        documents=documents,
        jobs=jobs,
        queue=MemoryQueueClient(),
        document_jobs=DocumentJobService(queue=MemoryQueueClient(), jobs=jobs),
        settings=settings,
        blobs=blobs,
    )
    await reconciler.run(user_id="u1")
    listed = await service.list_documents(user_id="u1")
    assert listed == []
    assert "u1/stale/source" not in blobs.objects


@pytest.mark.asyncio
async def test_sign_put_includes_size_range(settings: Settings) -> None:
    _, _, _, _, _, _, service = _stack(settings)
    checksum = hashlib.sha256(b"hi").hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="note.md",
            mime_type="text/markdown",
            size_bytes=2,
            checksum_sha256=checksum,
        ),
    )
    assert upload.headers["Content-Type"] == "text/markdown"
    assert upload.headers["Content-Length"] == "2"


@pytest.mark.asyncio
async def test_embed_texts_preserves_independent_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app.providers.embeddings.litellm import LiteLLMEmbeddingClient

    calls: list[int] = []

    async def fake_aembedding(**kwargs):
        batch = kwargs["input"]
        calls.append(len(batch))
        return SimpleNamespace(
            data=[{"index": 0, "embedding": [0.1] * 8}]
        )

    monkeypatch.setattr("app.providers.embeddings.litellm.aembedding", fake_aembedding)
    client = LiteLLMEmbeddingClient(
        Settings(
            app_name="t",
            environment="test",
            gcp_project_id="p",
            embedding_dimensions=8,
        )
    )
    vectors = await client.embed_texts(["a"] * 20)
    assert len(vectors) == 20
    assert calls == [1] * 20


def test_split_text_never_exceeds_target() -> None:
    giant = "x" * 9000
    chunks = split_text(giant, target_chars=200, overlap=40)
    assert chunks
    assert all(len(chunk) <= 200 for chunk in chunks)
    paragraph = ("word " * 50 + "\n\n") * 5 + "y" * 1500
    mixed = split_text(paragraph, target_chars=200, overlap=20)
    assert mixed
    assert all(len(chunk) <= 200 for chunk in mixed)


def test_cosine_distance_to_similarity_bounds() -> None:
    from app.providers.vector.base import cosine_distance_to_similarity

    assert cosine_distance_to_similarity(0.0) == 1.0
    assert cosine_distance_to_similarity(1.0) == 0.0
    assert cosine_distance_to_similarity(0.25) == pytest.approx(0.75)
    assert cosine_distance_to_similarity(-0.1) == 1.0
    assert cosine_distance_to_similarity(2.0) == 0.0


@pytest.mark.asyncio
async def test_memory_vector_rejects_dimension_mismatch() -> None:
    store = MemoryVectorStore()
    from app.providers.vector.base import VectorRecord

    await store.upsert(
        user_id="u1",
        records=[
            VectorRecord(
                chunk=DocumentChunk(
                    chunk_id="d1:0000",
                    document_id="d1",
                    ordinal=0,
                    text="hello",
                ),
                embedding=[0.1, 0.2],
            )
        ],
    )
    with pytest.raises(ValueError, match="dimension"):
        await store.query(user_id="u1", embedding=[0.1] * 8, top_k=4)


@pytest.mark.asyncio
async def test_memory_vector_isolates_tenants() -> None:
    store = MemoryVectorStore()
    from app.providers.vector.base import VectorRecord

    for uid in ("alice", "bob"):
        await store.upsert(
            user_id=uid,
            records=[
                VectorRecord(
                    chunk=DocumentChunk(
                        chunk_id="same-doc:0000",
                        document_id="same-doc",
                        ordinal=0,
                        text=f"secret for {uid}",
                    ),
                    embedding=[1.0, 0.0],
                )
            ],
        )
    alice = await store.query(user_id="alice", embedding=[1.0, 0.0], top_k=4)
    bob = await store.query(user_id="bob", embedding=[1.0, 0.0], top_k=4)
    assert alice[0].text == "secret for alice"
    assert bob[0].text == "secret for bob"
    assert all(0.0 <= hit.score <= 1.0 for hit in alice)


@pytest.mark.asyncio
async def test_reindex_twice_uses_new_job_ids(settings: Settings) -> None:
    blobs, documents, jobs, _, vectors, processor, service = _stack(settings)
    payload = b"# notes\nphotosynthesis"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="note.md",
            mime_type="text/markdown",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    ingest = JobEnvelope(
        job_id=ingest_job_id(upload.document_id),
        job_type="ingest_document",
        user_id="u1",
        payload=DocumentJobPayload(document_id=upload.document_id),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(ingest) == "succeeded"

    from app.schema import DocumentReindexRequest
    from app.services.document_job_service import reindex_job_id

    first = await service.reindex(
        user_id="u1",
        document_id=upload.document_id,
        request=DocumentReindexRequest(vector_backend="firestore"),
    )
    assert first.generation == 1
    assert first.pending_generation == 2
    assert first.status == "processing"
    first_id = first.pending_job_id
    env1 = JobEnvelope(
        job_id=first_id,
        job_type="reindex_document",
        user_id="u1",
        payload=DocumentJobPayload(
            document_id=upload.document_id,
            vector_backend="firestore",
            source_backend="firestore",
            generation=2,
            operation_id=first.operation_id,
        ),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(env1) == "succeeded"
    second = await service.reindex(
        user_id="u1",
        document_id=upload.document_id,
        request=DocumentReindexRequest(vector_backend="firestore"),
    )
    assert second.generation == 2
    assert second.pending_generation == 3
    second_id = second.pending_job_id
    assert first_id != second_id
    env2 = JobEnvelope(
        job_id=second_id,
        job_type="reindex_document",
        user_id="u1",
        payload=DocumentJobPayload(
            document_id=upload.document_id,
            vector_backend="firestore",
            source_backend="firestore",
            generation=3,
            operation_id=second.operation_id,
        ),
        created_at=datetime.now(UTC),
    )
    assert await processor.process(env2) == "succeeded"
    _ = jobs, vectors, documents


@pytest.mark.asyncio
async def test_reindex_payload_keeps_source_backend(settings: Settings) -> None:
    blobs, _, jobs, _, _, processor, service = _stack(
        settings,
        vectors=VectorStoreRouter(
            {"firestore": MemoryVectorStore(), "vertex": MemoryVectorStore(backend="vertex")}
        ),
    )
    queue = MemoryQueueClient()
    service._document_jobs = DocumentJobService(queue=queue, jobs=jobs)
    payload = b"# notes\nhello"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="note.md",
            mime_type="text/markdown",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    await service.complete_upload(user_id="u1", document_id=upload.document_id)
    ingest_msg = next(job for job in queue.published if job.job_type == "ingest_document")
    assert await processor.process(ingest_msg) == "succeeded"
    record = await service.get_document(user_id="u1", document_id=upload.document_id)
    assert record.vector_backend == "firestore"
    from app.schema import DocumentReindexRequest

    queued = await service.reindex(
        user_id="u1",
        document_id=upload.document_id,
        request=DocumentReindexRequest(vector_backend="vertex"),
    )
    assert queued.vector_backend == "firestore"
    assert queued.generation == 1
    assert queued.pending_generation == 2
    assert queued.pending_vector_backend == "vertex"
    reindex_msg = next(job for job in queue.published if job.job_type == "reindex_document")
    assert reindex_msg.payload.vector_backend == "vertex"
    assert reindex_msg.payload.source_backend == "firestore"


@pytest.mark.asyncio
async def test_enqueue_failure_does_not_advance_status(settings: Settings) -> None:
    class _FailQueue:
        async def publish(self, job: JobEnvelope) -> str:
            raise RuntimeError("pubsub down")

    blobs, documents, jobs, _, _, _, service = _stack(settings)
    service._document_jobs = DocumentJobService(queue=_FailQueue(), jobs=jobs)  # type: ignore[arg-type]
    payload = b"# notes\nhello"
    checksum = hashlib.sha256(payload).hexdigest()
    upload = await service.start_upload(
        user_id="u1",
        request=DocumentUploadRequest(
            filename="note.md",
            mime_type="text/markdown",
            size_bytes=len(payload),
            checksum_sha256=checksum,
        ),
    )
    await blobs.upload(source_path("u1", upload.document_id), payload, content_type="text/markdown")
    with pytest.raises(DocumentError) as exc:
        await service.complete_upload(user_id="u1", document_id=upload.document_id)
    assert exc.value.code == "enqueue_failed"
    record = await documents.get_document(user_id="u1", document_id=upload.document_id)
    assert record is not None
    assert record.status == "queued"
    assert record.pending_job_id == f"ingest:{upload.document_id}:{record.operation_id}"


def test_cross_tenant_document_routes_are_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _documents_app(monkeypatch)
    other = AuthUser(uid="other-user", email="o@example.com")
    with TestClient(app) as client:
        payload = b"# note\n"
        checksum = hashlib.sha256(payload).hexdigest()
        started = client.post(
            "/documents/uploads",
            json={
                "filename": "note.md",
                "mime_type": "text/markdown",
                "size_bytes": len(payload),
                "checksum_sha256": checksum,
            },
        )
        assert started.status_code == 200
        document_id = started.json()["document_id"]
        app.dependency_overrides[get_current_user] = lambda: other
        denied = client.get(f"/documents/{document_id}")
        assert denied.status_code == 404
        listed = client.get("/documents")
        assert listed.status_code == 200
        assert listed.json()["documents"] == []
