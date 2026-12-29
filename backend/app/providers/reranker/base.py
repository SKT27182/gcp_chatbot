"""Reranker protocol — optional second-stage ranking of vector hits."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from app.providers.vector.base import VectorHit


@runtime_checkable
class Reranker(Protocol):
    async def rerank(
        self,
        *,
        query: str,
        hits: list[VectorHit],
        top_k: int,
    ) -> list[VectorHit]: ...

    async def close(self) -> None: ...
