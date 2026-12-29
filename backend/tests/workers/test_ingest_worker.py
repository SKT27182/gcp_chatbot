"""Ingest worker Pub/Sub push mapping."""

from __future__ import annotations

import base64
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.providers.job_store.memory import MemoryJobStore
from app.schema import DocumentJobPayload, JobEnvelope
from app.worker.ingest import create_ingest_app


class _SkipProcessor:
    async def process(self, envelope: JobEnvelope) -> str:
        _ = envelope
        return "skipped"


class _OkProcessor:
    async def process(self, envelope: JobEnvelope) -> str:
        _ = envelope
        return "succeeded"


def _push_body(envelope: JobEnvelope) -> dict:
    raw = envelope.model_dump_json().encode("utf-8")
    return {"message": {"data": base64.b64encode(raw).decode("ascii"), "messageId": "m1"}}


@pytest.fixture
def settings() -> Settings:
    return Settings(
        app_name="test",
        environment="test",
        litellm_model="vertex_ai/gemini-3.5-flash-lite",
        gcp_project_id="",
        auth_disabled=True,
        documents_enabled=True,
    )


def test_ingest_skipped_returns_503(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr("app.worker.ingest.create_job_store", lambda _s: MemoryJobStore())
    app = create_ingest_app(settings)
    # Replace processors after lifespan by constructing without going through factories
    with TestClient(app) as client:
        client.app.state.ingest_processor = _SkipProcessor()
        client.app.state.delete_processor = _SkipProcessor()
        envelope = JobEnvelope(
            job_id="ingest:d1",
            job_type="ingest_document",
            user_id="u1",
            payload=DocumentJobPayload(document_id="d1"),
            created_at=datetime.now(UTC),
        )
        response = client.post("/internal/pubsub/document", json=_push_body(envelope))
        assert response.status_code == 503


def test_ingest_success_acks(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setattr("app.worker.ingest.create_job_store", lambda _s: MemoryJobStore())
    app = create_ingest_app(settings)
    with TestClient(app) as client:
        client.app.state.ingest_processor = _OkProcessor()
        client.app.state.delete_processor = _OkProcessor()
        envelope = JobEnvelope(
            job_id="ingest:d1",
            job_type="ingest_document",
            user_id="u1",
            payload=DocumentJobPayload(document_id="d1"),
            created_at=datetime.now(UTC),
        )
        response = client.post("/internal/pubsub/document", json=_push_body(envelope))
        assert response.status_code == 200
        assert response.json()["status"] == "succeeded"


def test_internal_reconcile_sweeps_all_users(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr("app.worker.ingest.create_job_store", lambda _s: MemoryJobStore())
    app = create_ingest_app(settings)
    with TestClient(app) as client:
        response = client.post("/internal/reconcile")
        assert response.status_code == 200
        body = response.json()
        assert body["outbox"] == 0
        assert body["stale_uploads"] == 0
