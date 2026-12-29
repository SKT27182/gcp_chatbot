"""Embedding client protocol — text and images in one vector space."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol, runtime_checkable


class EmbeddingTask(StrEnum):
    DOCUMENT = "document"
    QUERY = "query"


@runtime_checkable
class EmbeddingClient(Protocol):
    dimensions: int

    async def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: EmbeddingTask = EmbeddingTask.DOCUMENT,
    ) -> list[list[float]]: ...

    async def embed_images(
        self,
        images: list[bytes],
        *,
        mime_type: str,
        task_type: EmbeddingTask = EmbeddingTask.DOCUMENT,
    ) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...

    async def close(self) -> None: ...
