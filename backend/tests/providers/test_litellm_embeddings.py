import asyncio
import base64
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.providers.embeddings import litellm


def client(concurrency=3):
    return litellm.LiteLLMEmbeddingClient(Settings(
        environment="test", gcp_project_id="test-project",
        embedding_dimensions=2, embedding_concurrency=concurrency,
    ))


@pytest.mark.asyncio
async def test_text_chunks_are_independent_ordered_and_concurrency_bounded(monkeypatch):
    active = peak = 0
    calls = []

    async def embedding(**kwargs):
        nonlocal active, peak
        calls.append(kwargs)
        active += 1
        peak = max(peak, active)
        index = int(kwargs["input"][0])
        await asyncio.sleep((5 - index % 5) * 0.001)
        active -= 1
        # Model Gemini's combined-parts response: always one vector.
        return SimpleNamespace(data=[{"index": 0, "embedding": [float(index), 1.0]}])

    monkeypatch.setattr(litellm, "aembedding", embedding)
    vectors = await client().embed_texts([str(i) for i in range(35)])
    assert vectors == [[float(i), 1.0] for i in range(35)]
    assert len(calls) == 35
    assert all(len(call["input"]) == 1 for call in calls)
    assert peak == 3 and active == 0


@pytest.mark.asyncio
async def test_images_are_independent_and_query_remains_single(monkeypatch):
    calls = []

    async def embedding(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(data=[{"index": 0, "embedding": [1.0, 2.0]}])

    monkeypatch.setattr(litellm, "aembedding", embedding)
    adapter = client()
    images = [bytes([i]) for i in range(7)]
    assert len(await adapter.embed_images(images, mime_type="image/png")) == 7
    assert [call["input"] for call in calls] == [
        ["data:image/png;base64," + base64.b64encode(value).decode("ascii")]
        for value in images
    ]
    assert await adapter.embed_query("question") == [1.0, 2.0]
    assert calls[-1]["input"] == ["question"]
    assert calls[-1]["task_type"] == "RETRIEVAL_QUERY"
    before = len(calls)
    assert await adapter.embed_texts([]) == []
    assert await adapter.embed_images([], mime_type="image/png") == []
    assert len(calls) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_caller", [False, True])
async def test_failed_or_cancelled_group_stops_sibling_requests(monkeypatch, cancel_caller):
    entered = asyncio.Event()
    active = 0

    async def embedding(**kwargs):
        nonlocal active
        active += 1
        try:
            if active == 3:
                entered.set()
            await entered.wait()
            if kwargs["input"] == ["fail"] and not cancel_caller:
                return SimpleNamespace(data=[])
            await asyncio.Event().wait()
        finally:
            active -= 1

    monkeypatch.setattr(litellm, "aembedding", embedding)
    operation = asyncio.create_task(client().embed_texts(["fail", "second", "third"]))
    await asyncio.wait_for(entered.wait(), timeout=1)
    if cancel_caller:
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
    else:
        with pytest.raises(RuntimeError, match="embedding count 0 != 1"):
            await operation
    assert active == 0


@pytest.mark.parametrize("vector,message", [([1.0], "embedding dim"), ([float("nan"), 1.0], "non-finite")])
def test_invalid_provider_vectors_remain_rejected(vector, message):
    with pytest.raises(RuntimeError, match=message):
        litellm._embeddings_from_response(
            SimpleNamespace(data=[{"index": 0, "embedding": vector}]), expected=1, dimensions=2
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError(), SimpleNamespace(status_code=503)])
async def test_document_embedding_failure_never_retries(monkeypatch, error):
    calls = 0

    class Unavailable(Exception):
        status_code = 503

    async def embedding(**kwargs):
        nonlocal calls
        calls += 1
        assert kwargs["num_retries"] == 0
        raise error if isinstance(error, Exception) else Unavailable()

    monkeypatch.setattr(litellm, "aembedding", embedding)
    with pytest.raises(Exception):
        await client().embed_texts(["document"])
    assert calls == 1


@pytest.mark.asyncio
async def test_document_ai_disables_sdk_processing_retries():
    from google.cloud import documentai_v1 as documentai
    from app.providers.document_parser.layout_parser import _DocumentAiClient

    calls = []
    class Client:
        def process_document(self, *, request, retry):
            calls.append(request)
            assert retry is None
            return SimpleNamespace(document="parsed")

    adapter = object.__new__(_DocumentAiClient)
    adapter._documentai = documentai
    adapter._processor = "projects/test/locations/us/processors/test"
    adapter._client = Client()
    assert await adapter.process(mime_type="text/html", data=b"<p>sample</p>") == "parsed"
    assert len(calls) == 1
