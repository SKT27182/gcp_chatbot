"""In-memory vector store for tests (cosine similarity)."""

from __future__ import annotations

import math

from app.providers.vector.base import VectorHit, VectorRecord
from app.schema import VectorBackend


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError(f"embedding dimension mismatch: {len(a)} != {len(b)}")
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return max(0.0, min(1.0, dot / (na * nb)))


class MemoryVectorStore:
    def __init__(self, *, backend: VectorBackend = "firestore") -> None:
        self.backend: VectorBackend = backend
        self._rows: dict[tuple[str, str], VectorRecord] = {}

    async def upsert(self, *, user_id: str, records: list[VectorRecord]) -> None:
        for record in records:
            self._rows[(user_id, record.chunk.chunk_id)] = record

    async def delete_document(
        self, *, user_id: str, document_id: str, generation: int | None = None
    ) -> int:
        keys = []
        for key, record in self._rows.items():
            if key[0] != user_id or record.chunk.document_id != document_id:
                continue
            if generation is not None and record.generation != generation:
                continue
            keys.append(key)
        for key in keys:
            del self._rows[key]
        return len(keys)

    async def query(
        self,
        *,
        user_id: str,
        embedding: list[float],
        top_k: int,
        document_ids: list[str] | None = None,
        document_generations: dict[str, int] | None = None,
    ) -> list[VectorHit]:
        allowed = set(document_ids) if document_ids is not None else None
        scored: list[VectorHit] = []
        for (uid, _), record in self._rows.items():
            if uid != user_id:
                continue
            if allowed is not None and record.chunk.document_id not in allowed:
                continue
            if document_generations is not None and document_generations.get(record.chunk.document_id) != record.generation:
                continue
            score = _cosine(embedding, record.embedding)
            chunk = record.chunk
            scored.append(
                VectorHit(
                    chunk_id=chunk.chunk_id,
                    document_id=chunk.document_id,
                    ordinal=chunk.ordinal,
                    kind=chunk.kind,
                    text=chunk.text,
                    filename=record.filename,
                    score=score,
                    generation=record.generation,
                    page=chunk.page,
                    image_path=chunk.image_path,
                    mime_type=record.mime_type,
                    heading_path=chunk.heading_path,
                )
            )
        scored.sort(key=lambda hit: hit.score, reverse=True)
        return scored[:top_k]

    async def close(self) -> None:
        return None
