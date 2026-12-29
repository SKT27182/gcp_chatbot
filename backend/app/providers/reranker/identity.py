"""Pass-through reranker (no-op)."""

from __future__ import annotations

from app.providers.vector.base import VectorHit


class IdentityReranker:
    async def rerank(
        self,
        *,
        query: str,
        hits: list[VectorHit],
        top_k: int,
    ) -> list[VectorHit]:
        _ = query
        return hits[:top_k]

    async def close(self) -> None:
        return None
