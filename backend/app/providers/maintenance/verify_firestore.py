"""Read-only release check for generation queries and auth-session TTL."""
import argparse
import asyncio
from google.cloud import firestore_admin_v1
from app.core.config import Settings
from app.providers.vector.firestore import FirestoreVectorStore
from app.providers.document_store.firestore import FirestoreDocumentStore


async def verify(project: str, database: str) -> None:
    admin = firestore_admin_v1.FirestoreAdminClient()
    name = f"projects/{project}/databases/{database}/collectionGroups/auth_sessions/fields/purge_after"
    field = await asyncio.to_thread(admin.get_field, name=name)
    if field.ttl_config.state != firestore_admin_v1.types.Field.TtlConfig.State.ACTIVE:
        raise RuntimeError("Auth-session TTL is not ACTIVE")
    rebuild_name = f"projects/{project}/databases/{database}/collectionGroups/settings/fields/rebuild_pending"
    rebuild = await asyncio.to_thread(admin.get_field, name=rebuild_name)
    if not any(index.query_scope == firestore_admin_v1.types.Index.QueryScope.COLLECTION_GROUP
               and index.state == firestore_admin_v1.types.Index.State.READY for index in rebuild.index_config.indexes):
        raise RuntimeError("Chunking rebuild collection-group index is not READY")
    documents = FirestoreDocumentStore(Settings(environment="test", gcp_project_id=project, firestore_database=database))
    try:
        await documents.list_rebuild_settings(limit=1)
    finally:
        await documents.close()
    store = FirestoreVectorStore(Settings(environment="test", gcp_project_id=project,
                                         firestore_database=database, embedding_dimensions=768))
    try:
        # A real filtered nearest-neighbor query proves the COLLECTION index is
        # serving, even when the library has been deliberately emptied.
        await store.query(user_id="_rollout_index_check", embedding=[1.0] + [0.0] * 767,
                          top_k=1, document_generations={"_nonexistent_document": 1})
    finally:
        await store.close()
    print("Firestore generation and chunking rebuild queries succeeded; auth-session TTL is ACTIVE")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--database", default="(default)")
    args = parser.parse_args()
    asyncio.run(verify(args.project, args.database))


if __name__ == "__main__":
    main()
