"""Audit orphan chatbot objects; cleanup requires an empty, drained library.

Run from backend with uv. No source contents, credentials or auth-session tokens
are included in the report. Vertex serving must remain disabled for this rollout.
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from google.api_core.exceptions import NotFound
from google.cloud import firestore, storage

DOCUMENT_JOBS = {"ingest_document", "reindex_document", "delete_document"}


def document_key(path: str) -> tuple[str, str] | None:
    parts = path.split("/")
    if len(parts) == 4 and parts[0] == "users" and parts[2] == "documents":
        return parts[1], parts[3]
    return None


def blob_key(path: str) -> tuple[str, str] | None:
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] and parts[1] and parts[2] in {"source", "figures", "parsed"}:
        return parts[0], parts[1]
    return None


def vector_key(path: str, data: dict) -> tuple[str, str] | None:
    parts = path.split("/")
    doc_id = data.get("document_id")
    if (len(parts) == 4 and parts[0] == "users" and parts[2] in {"rag_chunks", "vertex_chunks"}
            and isinstance(doc_id, str) and doc_id and "/" not in doc_id):
        return parts[1], doc_id
    return None


def library_state(client) -> tuple[set[tuple[str, str]], list[str], list[str]]:
    documents = set()
    for snap in client.collection_group("documents").stream():
        key = document_key(snap.reference.path)
        if key is None:
            raise RuntimeError("Unrecognized document location; refusing cleanup")
        documents.add(key)
    jobs = [snap.reference.path for snap in client.collection_group("jobs").stream()
            if (data := snap.to_dict() or {}).get("job_type") in DOCUMENT_JOBS
            and data.get("status") in {"queued", "running"}]
    outbox = [snap.reference.path for snap in client.collection("job_outbox").stream()
              if not (data := snap.to_dict() or {}).get("sent", False)
              and (data.get("envelope") or {}).get("job_type") in DOCUMENT_JOBS]
    return documents, jobs, outbox


def assert_drained(client) -> None:
    documents, jobs, outbox = library_state(client)
    if documents or jobs or outbox:
        raise RuntimeError("Cleanup requires no document metadata, queued/running document jobs, or pending document outbox")


def audit(client, bucket, *, cleanup: bool = False, report: dict | None = None) -> dict:
    documents, jobs, outbox = library_state(client)
    report = {} if report is None else report
    report.update({"created_at": datetime.now(UTC).isoformat(), "cleanup": cleanup,
              "document_count": len(documents), "active_document_jobs": jobs, "pending_document_outbox": outbox,
              "orphan_blobs": [], "orphan_vectors": [], "unrecognized": [], "deleted": []})
    if cleanup:
        assert_drained(client)
    # Include archived object generations from older bucket configurations.
    for blob in bucket.list_blobs(versions=True):
        key = blob_key(blob.name)
        if key is None:
            report["unrecognized"].append(blob.name)
            continue
        if key in documents:
            continue
        item = {"path": blob.name, "generation": str(blob.generation)}
        report["orphan_blobs"].append(item)
        if cleanup:
            assert_drained(client)
            if client.document(f"users/{key[0]}/documents/{key[1]}").get().exists:
                raise RuntimeError("A document appeared during cleanup")
            try:
                blob.delete(if_generation_match=blob.generation)
            except NotFound:
                pass
            report["deleted"].append(item)
    for collection in ("rag_chunks", "vertex_chunks"):
        for snap in client.collection_group(collection).stream():
            key = vector_key(snap.reference.path, snap.to_dict() or {})
            if key is None:
                report["unrecognized"].append(snap.reference.path)
                continue
            if key in documents:
                continue
            report["orphan_vectors"].append(snap.reference.path)
            if cleanup:
                assert_drained(client)
                if client.document(f"users/{key[0]}/documents/{key[1]}").get().exists:
                    raise RuntimeError("A document appeared during cleanup")
                # Refuse to erase a vector that changed since the audit read.
                snap.reference.delete(option=client.write_option(last_update_time=snap.update_time))
                report["deleted"].append(snap.reference.path)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--database", default="(default)")
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()
    client = firestore.Client(project=args.project, database=args.database)
    bucket = storage.Client(project=args.project).get_bucket(args.bucket)
    # Verify bucket ownership before touching objects from an explicit name.
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    from urllib.parse import quote
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    response = AuthorizedSession(credentials).get(
        f"https://cloudresourcemanager.googleapis.com/v1/projects/{quote(args.project, safe='')}", timeout=20)
    response.raise_for_status()
    if str(bucket.project_number) != str(response.json()["projectNumber"]):
        raise RuntimeError("Bucket belongs to a different project")
    result = {"project": args.project, "database": args.database, "bucket": args.bucket}
    try:
        audit(client, bucket, cleanup=args.cleanup, report=result)
    except Exception as exc:
        result["error"] = type(exc).__name__
        raise
    finally:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n")
    print(f"Report saved: {args.report}; orphan blobs={len(result['orphan_blobs'])}, vectors={len(result['orphan_vectors'])}")


if __name__ == "__main__":
    main()
