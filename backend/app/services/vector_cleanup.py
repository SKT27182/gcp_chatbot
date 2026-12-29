"""Idempotent retirement of exact generations, with durable cleanup intent."""
from app.providers.document_store.base import DocumentStore
from app.providers.vector.router import VectorStoreRouter
from app.schema import DocumentRecord


async def cleanup_vectors(documents: DocumentStore, vectors: VectorStoreRouter, record: DocumentRecord) -> bool:
    current = await documents.get_document(user_id=record.user_id, document_id=record.document_id)
    if current is None or not current.cleanup_pending or current.status_version != record.status_version:
        return False
    for target in current.cleanup_targets:
        if not vectors.is_available(target.backend):
            raise RuntimeError("Cleanup backend is unavailable")
        await vectors.delete_document(backend=target.backend, user_id=current.user_id,
                                      document_id=current.document_id, generation=target.generation)
    updated = await documents.update_document(user_id=current.user_id, document_id=current.document_id,
                                              cleanup_targets=[], cleanup_pending=False,
                                              expected_version=current.status_version)
    return updated is not None
