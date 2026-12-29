"""Vertex AI Vector Search adapter (STREAM_UPDATE). Tested with fakes — no live index required."""

from __future__ import annotations

import asyncio
from typing import Any

from app.core.config import Settings
from app.providers.vector.base import VectorHit, VectorRecord, cosine_distance_to_similarity
from app.schema import VectorBackend
from app.utils.logger import get_logger

logger = get_logger(__name__)

_FIRESTORE_BATCH = 400
# Vertex datapoint metadata has a practical size cap; 0 disables truncation.
_DEFAULT_TEXT_CHARS = 10_000


def tenant_datapoint_id(user_id: str, chunk_id: str) -> str:
    """Vertex datapoint IDs are global in an index — namespace by uid."""
    return f"{user_id}:{chunk_id}"


def chunk_id_from_datapoint(user_id: str, datapoint_id: str) -> str:
    prefix = f"{user_id}:"
    if datapoint_id.startswith(prefix):
        return datapoint_id[len(prefix) :]
    return datapoint_id


class VertexIndexClient:
    """Narrow client so tests can inject a fake without a live index."""

    async def upsert_datapoints(self, datapoints: list[dict[str, Any]]) -> None: ...

    async def remove_datapoints(self, datapoint_ids: list[str]) -> None: ...

    async def find_neighbors(
        self,
        *,
        embedding: list[float],
        top_k: int,
        restricts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]: ...


class VertexVectorStore:
    backend: VectorBackend = "vertex"

    def __init__(
        self,
        settings: Settings,
        *,
        client: VertexIndexClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._injected = client is not None
        self._fs = None
        self._dimensions = settings.embedding_dimensions
        if client is None and not settings.vertex_vector_configured:
            raise ValueError("Vertex Vector Search env is not configured")

    def _live_client(self) -> VertexIndexClient:
        if self._client is not None:
            return self._client
        self._client = _AiPlatformIndexClient(self._settings)
        return self._client

    def _sidecar_col(self, user_id: str):
        from google.cloud import firestore

        if self._fs is None:
            kwargs: dict[str, str] = {"project": self._settings.gcp_project_id}
            if self._settings.firestore_database and self._settings.firestore_database != "(default)":
                kwargs["database"] = self._settings.firestore_database
            self._fs = firestore.AsyncClient(**kwargs)
        return self._fs.collection("users").document(user_id).collection("vertex_chunks")

    def _clip_text(self, text: str) -> str:
        limit = getattr(self._settings, "vertex_text_max_chars", _DEFAULT_TEXT_CHARS)
        if not limit or limit <= 0:
            return text
        return text[:limit]

    def _check_dim(self, embedding: list[float]) -> None:
        if self._dimensions and len(embedding) != self._dimensions:
            raise ValueError(
                f"embedding dimension mismatch: {len(embedding)} != {self._dimensions}"
            )

    async def upsert(self, *, user_id: str, records: list[VectorRecord]) -> None:
        if not records:
            return
        datapoints = []
        for record in records:
            self._check_dim(record.embedding)
            chunk = record.chunk
            dp_id = tenant_datapoint_id(user_id, chunk.chunk_id)
            datapoints.append(
                {
                    "datapoint_id": dp_id,
                    "feature_vector": record.embedding,
                    "restricts": [
                        {"namespace": "uid", "allow_list": [user_id]},
                        {"namespace": "document_id", "allow_list": [chunk.document_id]},
                        {"namespace": "generation", "allow_list": [str(record.generation)]},
                    ],
                    "crowding_tag": chunk.document_id,
                    "metadata": {
                        "generation": record.generation,
                        "document_id": chunk.document_id,
                        "ordinal": chunk.ordinal,
                        "kind": chunk.kind,
                        "text": self._clip_text(chunk.text),
                        "filename": record.filename,
                        "page": chunk.page,
                        "image_path": chunk.image_path,
                        "mime_type": record.mime_type,
                        "heading_path": chunk.heading_path,
                        "chunk_id": chunk.chunk_id,
                    },
                }
            )
        await self._live_client().upsert_datapoints(datapoints)
        if self._injected:
            return
        col = self._sidecar_col(user_id)
        assert self._fs is not None
        pending = 0
        batch = self._fs.batch()
        for record in records:
            chunk = record.chunk
            dp_id = tenant_datapoint_id(user_id, chunk.chunk_id)
            batch.set(
                col.document(dp_id),
                {
                    "datapoint_id": dp_id,
                    "chunk_id": chunk.chunk_id,
                    "document_id": chunk.document_id,
                    "ordinal": chunk.ordinal,
                    "kind": chunk.kind,
                    "text": self._clip_text(chunk.text),
                    "filename": record.filename,
                    "page": chunk.page,
                    "image_path": chunk.image_path,
                    "mime_type": record.mime_type,
                    "heading_path": list(chunk.heading_path or []),
                    "generation": record.generation,
                    "user_id": user_id,
                },
            )
            pending += 1
            if pending >= _FIRESTORE_BATCH:
                await batch.commit()
                batch = self._fs.batch()
                pending = 0
        if pending:
            await batch.commit()

    async def delete_document(
        self, *, user_id: str, document_id: str, generation: int | None = None
    ) -> int:
        ids: list[str] = []
        if self._injected:
            gens = [generation] if generation is not None else [1]
            ids = [
                tenant_datapoint_id(user_id, f"{document_id}:{gen}:{ordinal:04d}")
                for gen in gens
                for ordinal in range(200)
            ]
            ids.extend(
                tenant_datapoint_id(user_id, f"{document_id}:{ordinal:04d}")
                for ordinal in range(200)
            )
            await self._live_client().remove_datapoints(ids)
            return len(ids)

        col = self._sidecar_col(user_id)
        assert self._fs is not None
        query = col.where("document_id", "==", document_id)
        if generation is not None:
            query = query.where("generation", "==", generation)
        snaps = [doc async for doc in query.stream()]
        ids = []
        for snap in snaps:
            data = snap.to_dict() or {}
            ids.append(str(data.get("datapoint_id") or snap.id))
        for start in range(0, len(ids), _FIRESTORE_BATCH):
            await self._live_client().remove_datapoints(ids[start : start + _FIRESTORE_BATCH])
        pending = 0
        batch = self._fs.batch()
        for snap in snaps:
            batch.delete(snap.reference)
            pending += 1
            if pending >= _FIRESTORE_BATCH:
                await batch.commit()
                batch = self._fs.batch()
                pending = 0
        if pending:
            await batch.commit()
        return len(ids)

    async def query(
        self,
        *,
        user_id: str,
        embedding: list[float],
        top_k: int,
        document_ids: list[str] | None = None,
        document_generations: dict[str, int] | None = None,
    ) -> list[VectorHit]:
        if document_generations is not None:
            groups: dict[int, list[str]] = {}
            for doc_id, gen in document_generations.items():
                if document_ids is None or doc_id in document_ids:
                    groups.setdefault(gen, []).append(doc_id)
            parts = await asyncio.gather(*[self._query_generation(user_id=user_id, embedding=embedding, top_k=top_k, document_ids=ids, generation=gen) for gen, ids in groups.items()])
            return sorted([hit for part in parts for hit in part], key=lambda hit: hit.score, reverse=True)[:top_k]
        return await self._query_generation(user_id=user_id, embedding=embedding, top_k=top_k, document_ids=document_ids, generation=None)

    async def _query_generation(self, *, user_id: str, embedding: list[float], top_k: int, document_ids: list[str] | None, generation: int | None) -> list[VectorHit]:
        self._check_dim(embedding)
        restricts: list[dict[str, Any]] = [{"namespace": "uid", "allow_list": [user_id]}]
        if document_ids is not None:
            if not document_ids:
                return []
            restricts.append({"namespace": "document_id", "allow_list": document_ids})
        if generation is not None:
            restricts.append({"namespace": "generation", "allow_list": [str(generation)]})
        neighbors = await self._live_client().find_neighbors(
            embedding=embedding,
            top_k=top_k,
            restricts=restricts,
        )
        sidecar: dict[str, dict[str, Any]] = {}
        if not self._injected and any(not (item.get("metadata") or {}) for item in neighbors):
            col = self._sidecar_col(user_id)
            refs = []
            for item in neighbors:
                dp_id = str(item.get("datapoint_id") or "")
                if dp_id:
                    refs.append(col.document(dp_id))
            if refs and self._fs is not None:
                async for snap in self._fs.get_all(refs):
                    if snap.exists:
                        sidecar[snap.id] = snap.to_dict() or {}
        hits: list[VectorHit] = []
        for item in neighbors:
            dp_id = str(item.get("datapoint_id", ""))
            meta = item.get("metadata") or sidecar.get(dp_id) or {}
            if document_ids is not None and meta.get("document_id") not in document_ids:
                continue
            if generation is not None and int(meta.get("generation") or 0) != generation:
                continue
            chunk_id = str(meta.get("chunk_id") or chunk_id_from_datapoint(user_id, dp_id))
            hits.append(
                VectorHit(
                    chunk_id=chunk_id,
                    document_id=str(meta.get("document_id") or ""),
                    ordinal=int(meta.get("ordinal") or 0),
                    generation=int(meta.get("generation") or 0),
                    kind=meta.get("kind") or "text",
                    text=str(meta.get("text") or ""),
                    filename=str(meta.get("filename") or ""),
                    score=cosine_distance_to_similarity(item.get("distance") or 0.0),
                    page=meta.get("page"),
                    image_path=meta.get("image_path"),
                    mime_type=str(meta.get("mime_type") or ""),
                    heading_path=list(meta.get("heading_path") or []),
                )
            )
        return hits

    async def close(self) -> None:
        return None


class _AiPlatformIndexClient(VertexIndexClient):
    def __init__(self, settings: Settings) -> None:
        from google.cloud import aiplatform_v1

        self._settings = settings
        self._index_name = settings.vertex_vector_index
        self._endpoint_name = settings.vertex_vector_index_endpoint
        self._deployed_id = settings.vertex_vector_deployed_index_id
        regional_endpoint = _regional_endpoint(settings.vertex_vector_index_endpoint)
        index_options = {"api_endpoint": regional_endpoint} if regional_endpoint else None
        match_options = {
            "api_endpoint": settings.vertex_vector_public_endpoint_domain.strip()
        }
        self._index = aiplatform_v1.IndexServiceClient(client_options=index_options)
        self._match = aiplatform_v1.MatchServiceClient(client_options=match_options)
        self._aiplatform_v1 = aiplatform_v1

    async def upsert_datapoints(self, datapoints: list[dict[str, Any]]) -> None:
        v1 = self._aiplatform_v1
        points = []
        for item in datapoints:
            restricts = [
                v1.IndexDatapoint.Restriction(
                    namespace=r["namespace"],
                    allow_list=r["allow_list"],
                )
                for r in item.get("restricts") or []
            ]
            points.append(
                v1.IndexDatapoint(
                    datapoint_id=item["datapoint_id"],
                    feature_vector=item["feature_vector"],
                    restricts=restricts,
                    crowding_tag=v1.IndexDatapoint.CrowdingTag(
                        crowding_attribute=str(item.get("crowding_tag") or "")
                    ),
                )
            )

        def _upsert() -> None:
            self._index.upsert_datapoints(
                request=v1.UpsertDatapointsRequest(
                    index=self._index_name,
                    datapoints=points,
                )
            )

        await asyncio.to_thread(_upsert)

    async def remove_datapoints(self, datapoint_ids: list[str]) -> None:
        if not datapoint_ids:
            return
        v1 = self._aiplatform_v1

        def _remove() -> None:
            self._index.remove_datapoints(
                request=v1.RemoveDatapointsRequest(
                    index=self._index_name,
                    datapoint_ids=datapoint_ids,
                )
            )

        await asyncio.to_thread(_remove)

    async def find_neighbors(
        self,
        *,
        embedding: list[float],
        top_k: int,
        restricts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        v1 = self._aiplatform_v1
        dp_restricts = [
            v1.IndexDatapoint.Restriction(
                namespace=r["namespace"],
                allow_list=r["allow_list"],
            )
            for r in restricts
        ]

        def _query() -> list[dict[str, Any]]:
            response = self._match.find_neighbors(
                request=v1.FindNeighborsRequest(
                    index_endpoint=self._endpoint_name,
                    deployed_index_id=self._deployed_id,
                    queries=[
                        v1.FindNeighborsRequest.Query(
                            datapoint=v1.IndexDatapoint(
                                feature_vector=embedding,
                                restricts=dp_restricts,
                            ),
                            neighbor_count=top_k,
                        )
                    ],
                )
            )
            hits: list[dict[str, Any]] = []
            for neighbor in response.nearest_neighbors[0].neighbors if response.nearest_neighbors else []:
                hits.append(
                    {
                        "datapoint_id": neighbor.datapoint.datapoint_id,
                        "distance": neighbor.distance,
                        "metadata": {},
                    }
                )
            return hits

        return await asyncio.to_thread(_query)


def _regional_endpoint(index_endpoint: str) -> str | None:
    """Return the regional control-plane endpoint used for index mutations."""
    parts = index_endpoint.split("/")
    try:
        loc = parts[parts.index("locations") + 1]
    except (ValueError, IndexError):
        return None
    return f"{loc}-aiplatform.googleapis.com"
