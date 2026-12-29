"""Vector store protocol."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from app.schema import ChunkKind, DocumentChunk, VectorBackend


@dataclass
class VectorRecord:
    chunk: DocumentChunk
    embedding: list[float]
    filename: str = ""
    mime_type: str = ""
    generation: int = 1


def cosine_distance_to_similarity(distance: float) -> float:
    """Convert cosine distance to similarity in [0, 1]. Higher is better."""
    try:
        value = 1.0 - float(distance)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, value))


@dataclass
class VectorHit:
    chunk_id: str
    document_id: str
    ordinal: int
    kind: ChunkKind
    text: str
    filename: str
    # Cosine similarity in [0, 1]. Higher is better. Adapters must normalize
    # provider-specific distances before constructing a hit.
    score: float
    generation: int = 1
    page: int | None = None
    image_path: str | None = None
    mime_type: str = ""
    heading_path: list[str] = field(default_factory=list)


@runtime_checkable
class VectorStore(Protocol):
    backend: VectorBackend

    async def upsert(self, *, user_id: str, records: list[VectorRecord]) -> None: ...

    async def delete_document(
        self, *, user_id: str, document_id: str, generation: int | None = None
    ) -> int: ...

    async def query(
        self,
        *,
        user_id: str,
        embedding: list[float],
        top_k: int,
        document_ids: list[str] | None = None,
        document_generations: dict[str, int] | None = None,
    ) -> list[VectorHit]: ...

    async def close(self) -> None: ...
