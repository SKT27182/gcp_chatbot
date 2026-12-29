from datetime import UTC, datetime
from types import SimpleNamespace
import pytest
from app.providers.job_store.firestore import FirestoreJobStore


@pytest.mark.asyncio
async def test_firestore_claim_caps_processing_but_allows_fenced_terminal_recovery(monkeypatch):
    # Exercise the actual Firestore transaction callback without an emulator.
    monkeypatch.setattr("app.providers.job_store.firestore.firestore.async_transactional", lambda fn: fn)
    data = {"job_type": "ingest_document", "user_id": "u", "status": "queued", "attempts": 0,
            "created_at": datetime.now(UTC), "updated_at": datetime.now(UTC)}
    class Ref:
        async def get(self, **kwargs): return SimpleNamespace(exists=True, to_dict=lambda: dict(data))
    class Transaction:
        def update(self, ref, changes): data.update(changes)
    store = object.__new__(FirestoreJobStore)
    store._job_ref = lambda uid, jid: Ref()
    store._client = SimpleNamespace(transaction=Transaction)
    for attempt in range(1, 6):
        claimed = await store.claim_job(user_id="u", job_id="j", lease_seconds=-1, max_attempts=5)
        assert claimed.attempts == attempt and not claimed.attempts_exhausted
    recovery = await store.claim_job(user_id="u", job_id="j", lease_seconds=-1, max_attempts=5)
    assert recovery.attempts == 5 and recovery.attempts_exhausted
    assert recovery.fence_token and data["attempts"] == 5
    data.update(status="queued", attempts=2)
    duplicate = await store.claim_job(user_id="u", job_id="j", max_attempts=5, consume_attempt=False)
    assert duplicate.attempts == 2
    assert await store.claim_job(user_id="u", job_id="j", max_attempts=5) is None
    assert data["attempts"] == 2
