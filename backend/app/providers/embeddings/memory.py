"""Deterministic in-memory embeddings for tests (768-d)."""

from __future__ import annotations

import hashlib
import math

from app.providers.embeddings.base import EmbeddingTask


def _hash_vector(payload: bytes, dimensions: int) -> list[float]:
    digest = hashlib.sha256(payload).digest()
    values: list[float] = []
    seed = digest
    while len(values) < dimensions:
        seed = hashlib.sha256(seed).digest()
        for byte in seed:
            values.append((byte / 127.5) - 1.0)
            if len(values) >= dimensions:
                break
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


class MemoryEmbeddingClient:
    def __init__(self, *, dimensions: int = 768) -> None:
        self.dimensions = dimensions

    async def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: EmbeddingTask = EmbeddingTask.DOCUMENT,
    ) -> list[list[float]]:
        _ = task_type
        return [_hash_vector(text.encode("utf-8"), self.dimensions) for text in texts]

    async def embed_images(
        self,
        images: list[bytes],
        *,
        mime_type: str,
        task_type: EmbeddingTask = EmbeddingTask.DOCUMENT,
    ) -> list[list[float]]:
        _ = mime_type, task_type
        return [_hash_vector(image, self.dimensions) for image in images]

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed_texts([text], task_type=EmbeddingTask.QUERY)
        return vectors[0]

    async def close(self) -> None:
        return None
