"""Firestore transaction contracts exercised only when the emulator is running."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import Settings
from app.providers.document_store.firestore import FirestoreDocumentStore
from app.providers.job_store.firestore import FirestoreJobStore
from app.schema import DocumentJobPayload, DocumentRecord, JobEnvelope

pytestmark = pytest.mark.skipif(
    not os.getenv("FIRESTORE_EMULATOR_HOST"),
    reason="Firestore emulator is not running",
)


def _settings() -> Settings:
    return Settings(
        environment="test",
        adapter_family="gcp",
        gcp_project_id=os.getenv("GCLOUD_PROJECT", "demo-phase4"),
        auth_disabled=True,
        jobs_enabled=True,
        documents_enabled=True,
        document_pubsub_topic="test-documents",
    )


def _document(user_id: str, document_id: str, *, updated_at: datetime) -> DocumentRecord:
    return DocumentRecord(
        document_id=document_id,
        user_id=user_id,
        filename="notes.md",
        mime_type="text/markdown",
        size_bytes=10,
        checksum_sha256="a" * 64,
        status="uploading",
        source_uri=f"memory://{user_id}/{document_id}",
        created_at=updated_at,
        updated_at=updated_at,
    )


@pytest.mark.asyncio
async def test_quota_create_delete_and_collection_group_reconciliation() -> None:
    settings = _settings()
    store = FirestoreDocumentStore(settings)
    user_id = f"emulator-{uuid.uuid4().hex}"
    first = _document(
        user_id,
        "first",
        updated_at=datetime.now(UTC) - timedelta(hours=1),
    )

    assert (
        await store.create_document_with_quota(first, max_docs=1, max_bytes=10)
        is not None
    )
    assert (
        await store.create_document_with_quota(
            _document(user_id, "blocked", updated_at=datetime.now(UTC)),
            max_docs=1,
            max_bytes=20,
        )
        is None
    )

    stale = await store.list_stale_documents(
        before=datetime.now(UTC) - timedelta(minutes=10),
    )
    assert any(doc.user_id == user_id and doc.document_id == "first" for doc in stale)

    assert await store.delete_document_with_quota(
        user_id=user_id,
        document_id="first",
    )
    assert not await store.delete_document_with_quota(
        user_id=user_id,
        document_id="first",
    )
    assert (
        await store.create_document_with_quota(
            _document(user_id, "replacement", updated_at=datetime.now(UTC)),
            max_docs=1,
            max_bytes=10,
        )
        is not None
    )
    await store.delete_document_with_quota(
        user_id=user_id,
        document_id="replacement",
    )
    await store.close()


@pytest.mark.asyncio
async def test_running_job_requires_fence_and_sent_outbox_gets_ttl() -> None:
    settings = _settings()
    jobs = FirestoreJobStore(settings)
    user_id = f"emulator-{uuid.uuid4().hex}"
    envelope = JobEnvelope(
        job_id="ingest:doc",
        job_type="ingest_document",
        user_id=user_id,
        payload=DocumentJobPayload(document_id="doc"),
        created_at=datetime.now(UTC),
    )
    await jobs.create_job(
        job_id=envelope.job_id,
        job_type=envelope.job_type,
        user_id=user_id,
        document_id="doc",
    )
    claimed = await jobs.claim_job(user_id=user_id, job_id=envelope.job_id)
    assert claimed is not None and claimed.fence_token

    refused = await jobs.complete_job(
        user_id=user_id,
        job_id=envelope.job_id,
        status="failed",
    )
    assert refused.status == "running"
    completed = await jobs.complete_job(
        user_id=user_id,
        job_id=envelope.job_id,
        status="succeeded",
        fence_token=claimed.fence_token,
    )
    assert completed.status == "succeeded"

    await jobs.put_outbox(envelope)
    await jobs.mark_outbox_sent(user_id=user_id, job_id=envelope.job_id)
    snap = await jobs._outbox_ref(user_id, envelope.job_id).get()
    data = snap.to_dict() or {}
    assert data["sent"] is True
    assert data["expires_at"] > data["sent_at"]
    await jobs._outbox_ref(user_id, envelope.job_id).delete()
    await jobs._job_ref(user_id, envelope.job_id).delete()
    await jobs.close()


@pytest.mark.asyncio
async def test_auth_sessions_survive_service_restart_and_concurrent_activity():
    import time
    import asyncio
    from dataclasses import replace
    from app.auth.models import AuthUser
    from app.providers.auth_session.firestore import FirestoreAuthSessionStore
    from app.services.auth_session_service import AuthSessionService, SessionExpired
    now = time.time()
    clock = [now]
    store = FirestoreAuthSessionStore(_settings())
    service = AuthSessionService(store, lambda: clock[0])
    user = AuthUser(uid=f"emulator-auth-{uuid.uuid4().hex}", auth_time=int(now))
    _, record = await service.create(user)
    bound = replace(user, auth_session_hash=record.token_hash)
    clock[0] += 100
    await asyncio.gather(*(service.activity(bound) for _ in range(4)))
    restarted = AuthSessionService(store, lambda: clock[0])
    restored = await restarted.validate(user, record.token_hash)
    assert restored.idle_expires_at == clock[0] + 3600
    snap = await store._ref(user.uid, record.token_hash).get()
    assert snap.to_dict()["purge_after"].timestamp() == record.absolute_expires_at + 86400
    await store.revoke(user.uid, record.token_hash)
    with pytest.raises(SessionExpired): await restarted.validate(user, record.token_hash)
    await store._ref(user.uid, record.token_hash).delete()
    await store.close()
