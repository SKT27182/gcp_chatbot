"""LiteLLM Gemini Embedding 2 adapter (text + image, 768-d)."""

from __future__ import annotations

import asyncio
import base64
import math
import random
from typing import Any

from litellm import aembedding

from app.core.config import Settings
from app.providers.deadline import with_deadline
from app.providers.embeddings.base import EmbeddingTask
from app.utils.logger import get_logger

logger = get_logger(__name__)

_TEXT_BATCH = 16
_IMAGE_BATCH = 4
_VERTEX_TASK = {
    EmbeddingTask.DOCUMENT: "RETRIEVAL_DOCUMENT",
    EmbeddingTask.QUERY: "RETRIEVAL_QUERY",
}


class LiteLLMEmbeddingClient:
    """Independent Vertex embeddings with bounded concurrent requests."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._model = settings.embedding_model
        self.dimensions = settings.embedding_dimensions
        self._sema = asyncio.Semaphore(max(1, settings.embedding_concurrency))
        if not settings.gcp_project_id and self._model.startswith("vertex_ai/"):
            raise ValueError("GCP_PROJECT_ID is required for vertex embeddings")

    def _base_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "dimensions": self.dimensions,
        }
        if self._model.startswith("vertex_ai/"):
            kwargs["vertex_project"] = self._settings.gcp_project_id
            kwargs["vertex_location"] = "global"
            kwargs["vertex_ai_location"] = "global"
            kwargs["labels"] = self._settings.billing_labels_for("embeddings")
            creds = self._settings.google_application_credentials
            if creds:
                kwargs["vertex_credentials"] = creds
        return kwargs

    async def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: EmbeddingTask = EmbeddingTask.DOCUMENT,
    ) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _TEXT_BATCH):
            batch = texts[start : start + _TEXT_BATCH]
            vectors.extend(
                await self._embed_independently(batch, task_type=task_type)
            )
        return vectors

    async def embed_images(
        self,
        images: list[bytes],
        *,
        mime_type: str,
        task_type: EmbeddingTask = EmbeddingTask.DOCUMENT,
    ) -> list[list[float]]:
        if not images:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(images), _IMAGE_BATCH):
            batch = images[start : start + _IMAGE_BATCH]
            payload = [
                f"data:{mime_type};base64,{base64.b64encode(image).decode('ascii')}"
                for image in batch
            ]
            vectors.extend(
                await self._embed_independently(payload, task_type=task_type)
            )
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed_texts([text], task_type=EmbeddingTask.QUERY)
        return vectors[0]

    async def _embed_independently(
        self, payload: list[str], *, task_type: EmbeddingTask
    ) -> list[list[float]]:
        # Gemini Embedding 2 combines input parts into one vector. Each chunk or
        # figure must therefore have its own request; copying a combined vector
        # to multiple chunks would silently corrupt retrieval.
        tasks = [
            asyncio.create_task(
                self._embed_batch([item], task_type=task_type, expected=1)
            )
            for item in payload
        ]
        try:
            results = await asyncio.gather(*tasks)
            return [result[0] for result in results]
        finally:
            # gather preserves order but does not cancel siblings on failure.
            # Do not leave provider work running after this operation exits.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _embed_batch(
        self,
        payload: list[str],
        *,
        task_type: EmbeddingTask,
        expected: int,
    ) -> list[list[float]]:
        kwargs = self._base_kwargs()
        kwargs["input"] = payload
        kwargs["task_type"] = _VERTEX_TASK[task_type]
        # Document processing is one-shot. Keep query retries independent of
        # ingestion policy and disable LiteLLM's internal request retries too.
        attempts = 1 if task_type == EmbeddingTask.DOCUMENT else 4
        kwargs["num_retries"] = 0
        delay = 0.5
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                async with self._sema:
                    response = await with_deadline(
                        aembedding(**kwargs),
                        seconds=self._settings.adapter_timeout_seconds,
                        label="embedding",
                    )
                return _embeddings_from_response(
                    response, expected=expected, dimensions=self.dimensions
                )
            except Exception as exc:
                last_exc = exc
                if attempt + 1 == attempts or not _is_retryable(exc):
                    raise
                logger.warning(
                    "Embedding batch failed attempt=%s", attempt + 1, exc_info=True
                )
                await asyncio.sleep(delay + random.random() * 0.2)
                delay *= 2
        assert last_exc is not None
        raise last_exc

    async def close(self) -> None:
        return None


def _embeddings_from_response(
    response: Any, *, expected: int, dimensions: int
) -> list[list[float]]:
    rows = list(getattr(response, "data", None) or [])
    rows.sort(key=lambda item: int(item.get("index", 0)))
    vectors = [list(item["embedding"]) for item in rows]
    if len(vectors) != expected:
        raise RuntimeError(f"embedding count {len(vectors)} != {expected}")
    for vector in vectors:
        if len(vector) != dimensions:
            raise RuntimeError(f"embedding dim {len(vector)} != {dimensions}")
        if not all(math.isfinite(value) for value in vector):
            raise RuntimeError("embedding contained a non-finite value")
    return vectors


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    return status in (408, 409, 425, 429) or (
        isinstance(status, int) and 500 <= status < 600
    )
