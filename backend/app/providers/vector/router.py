"""Route upserts/queries to an allowlisted vector backend."""

from __future__ import annotations

from app.providers.vector.base import VectorHit, VectorRecord, VectorStore
from app.schema import DocumentError, VectorBackend


class VectorStoreRouter:
    def __init__(self, stores: dict[VectorBackend, VectorStore]) -> None:
        if "firestore" not in stores:
            raise ValueError("Firestore vector store is required")
        self._stores = stores

    def available(self) -> list[VectorBackend]:
        return list(self._stores.keys())

    def is_available(self, backend: VectorBackend) -> bool:
        return backend in self._stores

    def get(self, backend: VectorBackend) -> VectorStore:
        store = self._stores.get(backend)
        if store is None:
            raise DocumentError("backend_unavailable")
        return store

    async def upsert(
        self,
        *,
        backend: VectorBackend,
        user_id: str,
        records: list[VectorRecord],
    ) -> None:
        await self.get(backend).upsert(user_id=user_id, records=records)

    async def delete_document(
        self,
        *,
        backend: VectorBackend,
        user_id: str,
        document_id: str,
        generation: int | None = None,
    ) -> int:
        if not self.is_available(backend):
            return 0
        return await self.get(backend).delete_document(
            user_id=user_id, document_id=document_id, generation=generation
        )

    async def close(self) -> None:
        for store in self._stores.values():
            closer = getattr(store, "close", None)
            if closer is not None:
                result = closer()
                if hasattr(result, "__await__"):
                    await result

    async def query(
        self,
        *,
        backend: VectorBackend,
        user_id: str,
        embedding: list[float],
        top_k: int,
        document_ids: list[str] | None = None,
        document_generations: dict[str, int] | None = None,
    ) -> list[VectorHit]:
        return await self.get(backend).query(
            user_id=user_id,
            embedding=embedding,
            top_k=top_k,
            document_ids=document_ids,
            document_generations=document_generations,
        )
