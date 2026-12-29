"""Firestore vector search adapter (collection users/{uid}/rag_chunks)."""

from __future__ import annotations

import asyncio

from google.cloud import firestore
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector

from app.core.config import Settings
from app.providers.vector.base import VectorHit, VectorRecord, cosine_distance_to_similarity
from app.schema import VectorBackend
from app.utils.logger import get_logger

_FIRESTORE_IN_LIMIT = 30

logger = get_logger(__name__)


class FirestoreVectorStore:
    backend: VectorBackend = "firestore"

    def __init__(self, settings: Settings) -> None:
        if not settings.gcp_project_id:
            raise ValueError("GCP_PROJECT_ID is required for Firestore")
        kwargs: dict[str, str] = {"project": settings.gcp_project_id}
        if settings.firestore_database and settings.firestore_database != "(default)":
            kwargs["database"] = settings.firestore_database
        self._client = firestore.AsyncClient(**kwargs)
        self._dimensions = settings.embedding_dimensions

    def _col(self, user_id: str) -> firestore.AsyncCollectionReference:
        return self._client.collection("users").document(user_id).collection("rag_chunks")

    async def upsert(self, *, user_id: str, records: list[VectorRecord]) -> None:
        col = self._col(user_id)
        batch = self._client.batch()
        pending = 0
        for record in records:
            if self._dimensions and len(record.embedding) != self._dimensions:
                raise ValueError(
                    f"embedding dimension mismatch: {len(record.embedding)} != {self._dimensions}"
                )
            chunk = record.chunk
            batch.set(
                col.document(chunk.chunk_id),
                {
                    "chunk_id": chunk.chunk_id,
                    "document_id": chunk.document_id,
                    "user_id": user_id,
                    "ordinal": chunk.ordinal,
                    "kind": chunk.kind,
                    "text": chunk.text,
                    "page": chunk.page,
                    "image_path": chunk.image_path,
                    "heading_path": chunk.heading_path,
                    "filename": record.filename,
                    "mime_type": record.mime_type,
                    "generation": record.generation,
                    "embedding": Vector(record.embedding),
                },
            )
            pending += 1
            if pending >= 400:
                await batch.commit()
                batch = self._client.batch()
                pending = 0
        if pending:
            await batch.commit()

    async def delete_document(
        self, *, user_id: str, document_id: str, generation: int | None = None
    ) -> int:
        col = self._col(user_id)
        deleted = 0
        query = col.where("document_id", "==", document_id)
        if generation is not None:
            query = query.where("generation", "==", generation)
        while True:
            docs = [doc async for doc in query.limit(400).stream()]
            if not docs:
                break
            batch = self._client.batch()
            for doc in docs:
                batch.delete(doc.reference)
            await batch.commit()
            deleted += len(docs)
        return deleted

    async def query(
        self,
        *,
        user_id: str,
        embedding: list[float],
        top_k: int,
        document_ids: list[str] | None = None,
        document_generations: dict[str, int] | None = None,
    ) -> list[VectorHit]:
        # Subcollection query — needs a COLLECTION-scope vector index on rag_chunks,
        # not COLLECTION_GROUP (Firestore FailedPrecondition names the gcloud command).
        if self._dimensions and len(embedding) != self._dimensions:
            raise ValueError(
                f"embedding dimension mismatch: {len(embedding)} != {self._dimensions}"
            )
        if document_generations is not None:
            grouped: dict[int, list[str]] = {}
            for doc_id, generation in document_generations.items():
                if document_ids is None or doc_id in document_ids:
                    grouped.setdefault(generation, []).append(doc_id)
            batches = [(ids[i:i + 30], gen) for gen, ids in grouped.items() for i in range(0, len(ids), 30)]
        elif document_ids is not None:
            batches = [(document_ids[i:i + 30], None) for i in range(0, len(document_ids), 30)]
        else:
            batches = [(None, None)]
        parts = await asyncio.gather(*[
            self._query_batch(user_id=user_id, embedding=embedding, top_k=top_k,
                              document_ids=ids, generation=gen) for ids, gen in batches
        ])
        merged: dict[str, VectorHit] = {}
        for hits in parts:
            for hit in hits:
                existing = merged.get(hit.chunk_id)
                if existing is None or hit.score > existing.score:
                    merged[hit.chunk_id] = hit
        ranked = sorted(merged.values(), key=lambda hit: hit.score, reverse=True)
        return ranked[:top_k]

    async def close(self) -> None:
        close = getattr(self._client, "close", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result

    async def _query_batch(
        self,
        *,
        user_id: str,
        embedding: list[float],
        top_k: int,
        document_ids: list[str] | None,
        generation: int | None = None,
    ) -> list[VectorHit]:
        col = self._col(user_id)
        query = col
        if document_ids is not None:
            query = query.where("document_id", "in", document_ids)
        if generation is not None:
            query = query.where("generation", "==", generation)
        nearest = query.find_nearest(
            vector_field="embedding",
            query_vector=Vector(embedding),
            distance_measure=DistanceMeasure.COSINE,
            limit=top_k,
            distance_result_field="vector_distance",
        )
        hits: list[VectorHit] = []
        async for snap in nearest.stream():
            data = snap.to_dict() or {}
            hits.append(
                VectorHit(
                    chunk_id=str(data.get("chunk_id") or snap.id),
                    document_id=str(data.get("document_id", "")),
                    ordinal=int(data.get("ordinal") or 0),
                    generation=int(data.get("generation") or 0),
                    kind=data.get("kind") or "text",
                    text=str(data.get("text") or ""),
                    filename=str(data.get("filename") or ""),
                    score=cosine_distance_to_similarity(data.get("vector_distance") or 0.0),
                    page=data.get("page"),
                    image_path=data.get("image_path"),
                    mime_type=str(data.get("mime_type") or ""),
                    heading_path=list(data.get("heading_path") or []),
                )
            )
        return hits
