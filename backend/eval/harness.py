"""Golden RAG eval harness. `make eval` runs this against memory adapters."""

from __future__ import annotations

import json
from pathlib import Path

from app.core.config import Settings
from app.providers.blob.memory import MemoryBlobStore
from app.providers.document_store.memory import MemoryDocumentStore
from app.providers.embeddings.memory import MemoryEmbeddingClient
from app.providers.vector.base import VectorRecord
from app.providers.vector.memory import MemoryVectorStore
from app.providers.vector.router import VectorStoreRouter
from app.schema import DocumentChunk, DocumentRecord, RagOptions
from app.services.rag_service import RagService, citations_used
from datetime import UTC, datetime

GOLDEN = Path(__file__).with_name("golden.json")


async def run_eval() -> dict[str, float]:
    payload = json.loads(GOLDEN.read_text())
    settings = Settings(app_name="eval", environment="test", rag_top_k=4, rag_min_score=0.0)
    documents = MemoryDocumentStore()
    vectors = MemoryVectorStore()
    embeddings = MemoryEmbeddingClient(dimensions=8)
    now = datetime.now(UTC)
    for doc in payload["documents"]:
        await documents.create_document(
            DocumentRecord(
                document_id=doc["id"],
                user_id="eval",
                filename=doc["filename"],
                mime_type="text/plain",
                size_bytes=len(doc["text"]),
                checksum_sha256="a" * 64,
                status="ready",
                source_uri="memory://eval",
                created_at=now,
                updated_at=now,
            )
        )
        embedding = (await embeddings.embed_texts([doc["text"]]))[0]
        await vectors.upsert(
            user_id="eval",
            records=[
                VectorRecord(
                    chunk=DocumentChunk(
                        chunk_id=f"{doc['id']}:1:0000",
                        document_id=doc["id"],
                        ordinal=0,
                        text=doc["text"],
                    ),
                    embedding=embedding,
                )
            ],
        )
    rag = RagService(
        embeddings=embeddings,
        vectors=VectorStoreRouter({"firestore": vectors}),
        documents=documents,
        blobs=MemoryBlobStore(),
        settings=settings,
    )
    hits = 0
    cited = 0
    for case in payload["cases"]:
        result = await rag.retrieve(
            user_id="eval",
            query=case["query"],
            rag=RagOptions(enabled=True, document_ids=[doc["id"] for doc in payload["documents"]]),
        )
        expected = set(case["expected_document_ids"])
        got = {c.document_id for c in result.citations}
        if expected & got:
            hits += 1
        used = citations_used(case["sample_answer"], result.citations)
        if used:
            cited += 1
    total = max(len(payload["cases"]), 1)
    return {
        "recall_at_k": hits / total,
        "citation_precision": cited / total,
        "cases": float(total),
    }


def main() -> None:
    import asyncio

    scores = asyncio.run(run_eval())
    print(json.dumps(scores, indent=2))
    if scores["recall_at_k"] < 0.5:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
