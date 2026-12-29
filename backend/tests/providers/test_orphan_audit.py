from types import SimpleNamespace
import pytest
from app.providers.maintenance.gcp_audit import audit


class Client:
    def __init__(self, collections=None): self.collections = collections or {}; self.deleted = []
    def collection_group(self, name): return SimpleNamespace(stream=lambda: iter(self.collections.get(name, [])))
    collection = collection_group
    def document(self, path): return SimpleNamespace(get=lambda: SimpleNamespace(exists=False))
    def write_option(self, **kwargs): return kwargs


def snapshot(path, data, client):
    return SimpleNamespace(reference=SimpleNamespace(path=path, delete=lambda **kwargs: client.deleted.append(path)),
                           update_time=1, to_dict=lambda: data)


def blob(name, deleted):
    return SimpleNamespace(name=name, generation=123, delete=lambda **kwargs: deleted.append((name, kwargs)))


def test_audit_preserves_owned_objects_and_unknown_paths():
    client = Client()
    client.collections = {"documents": [snapshot("users/u/documents/owned", {}, client)],
                          "rag_chunks": [snapshot("users/u/rag_chunks/old", {"document_id": "gone"}, client)]}
    deleted = []
    bucket = SimpleNamespace(list_blobs=lambda **kwargs: [blob("u/owned/source", deleted), blob("u/owned/parsed/v1/hash/manifest.json", deleted), blob("u/gone/source", deleted), blob("unknown", deleted)])
    report = audit(client, bucket)
    assert report["orphan_blobs"] == [{"path": "u/gone/source", "generation": "123"}]
    assert report["unrecognized"] == ["unknown"]
    assert not deleted and not client.deleted
    with pytest.raises(RuntimeError, match="requires no document"): audit(client, bucket, cleanup=True)


def test_orphan_cache_is_owned_by_its_document_and_can_be_cleaned_after_drain():
    client = Client()
    deleted = []
    path = "u/gone/parsed/v1/hash/figures/1"
    report = audit(client, SimpleNamespace(list_blobs=lambda **kwargs: [blob(path, deleted)]), cleanup=True)
    assert report["orphan_blobs"] == [{"path": path, "generation": "123"}]
    assert deleted == [(path, {"if_generation_match": 123})]


@pytest.mark.parametrize("collection,data", [("jobs", {"job_type": "delete_document", "status": "running"}),
    ("job_outbox", {"sent": False, "envelope": {"job_type": "ingest_document"}})])
def test_cleanup_refuses_active_jobs_and_pending_outbox(collection, data):
    client = Client()
    client.collections[collection] = [snapshot("job", data, client)]
    with pytest.raises(RuntimeError): audit(client, SimpleNamespace(list_blobs=lambda **kwargs: []), cleanup=True)


def test_cleanup_uses_gcs_generation_and_firestore_update_preconditions():
    client = Client()
    client.collections["rag_chunks"] = [snapshot("users/u/rag_chunks/old", {"document_id": "gone"}, client)]
    deleted = []
    bucket = SimpleNamespace(list_blobs=lambda **kwargs: [blob("u/gone/source", deleted)])
    report = audit(client, bucket, cleanup=True)
    assert deleted == [("u/gone/source", {"if_generation_match": 123})]
    assert client.deleted == ["users/u/rag_chunks/old"] and len(report["deleted"]) == 2
