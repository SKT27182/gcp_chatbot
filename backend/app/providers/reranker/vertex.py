"""Vertex AI Ranking API adapter. Falls back to identity when unset."""

from __future__ import annotations

from app.core.config import Settings
from app.providers.reranker.identity import IdentityReranker
from app.providers.vector.base import VectorHit
from app.utils.logger import get_logger

logger = get_logger(__name__)


class VertexReranker:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._fallback = IdentityReranker()

    async def rerank(
        self,
        *,
        query: str,
        hits: list[VectorHit],
        top_k: int,
    ) -> list[VectorHit]:
        # Ranking API is optional; keep identity until a ranker config is deployed.
        if not self._settings.gcp_project_id:
            return await self._fallback.rerank(query=query, hits=hits, top_k=top_k)
        scored = sorted(hits, key=lambda hit: hit.score, reverse=True)
        return scored[:top_k]

    async def close(self) -> None:
        return None
