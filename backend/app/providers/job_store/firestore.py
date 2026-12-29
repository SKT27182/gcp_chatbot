"""Firestore job status adapter."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from google.cloud import firestore

from app.core.config import Settings
from app.schema import JobEnvelope, JobRecord, JobStatus, JobType
from app.utils.logger import get_logger

logger = get_logger(__name__)


class FirestoreJobStore:
    """JobStore backed by Firestore Native mode.

    Layout:
      users/{user_id}/jobs/{job_id}
    """

    def __init__(self, settings: Settings) -> None:
        if not settings.gcp_project_id:
            raise ValueError("GCP_PROJECT_ID is required for Firestore")

        kwargs: dict[str, str] = {"project": settings.gcp_project_id}
        if settings.firestore_database and settings.firestore_database != "(default)":
            kwargs["database"] = settings.firestore_database

        self._client = firestore.AsyncClient(**kwargs)
        logger.info(
            "Initialized FirestoreJobStore project=%s database=%s",
            settings.gcp_project_id,
            settings.firestore_database,
        )

    def _job_ref(self, user_id: str, job_id: str) -> firestore.AsyncDocumentReference:
        return (
            self._client.collection("users")
            .document(user_id)
            .collection("jobs")
            .document(job_id)
        )

    @staticmethod
    def _from_doc(job_id: str, data: dict) -> JobRecord:
        return JobRecord(
            job_id=job_id,
            job_type=data.get("job_type", "generate_session_title"),
            user_id=str(data.get("user_id", "")),
            session_id=data.get("session_id"),
            document_id=data.get("document_id"),
            status=data.get("status", "queued"),
            created_at=data.get("created_at") or datetime.now(UTC),
            updated_at=data.get("updated_at") or datetime.now(UTC),
            attempts=int(data.get("attempts") or 0),
            attempts_exhausted=bool(data.get("attempts_exhausted", False)),
            lease_expires_at=data.get("lease_expires_at"),
            last_error=data.get("last_error"),
            result_title=data.get("result_title"),
            fence_token=data.get("fence_token"),
        )

    async def create_job(
        self,
        *,
        job_id: str,
        job_type: JobType,
        user_id: str,
        session_id: str | None = None,
        document_id: str | None = None,
        created_at: datetime | None = None,
    ) -> JobRecord:
        ref = self._job_ref(user_id, job_id)
        now = created_at or datetime.now(UTC)

        @firestore.async_transactional
        async def _create(transaction: firestore.AsyncTransaction) -> JobRecord:
            snap = await ref.get(transaction=transaction)
            if snap.exists:
                return self._from_doc(job_id, snap.to_dict() or {})
            data = {
                "job_id": job_id,
                "job_type": job_type,
                "user_id": user_id,
                "session_id": session_id,
                "document_id": document_id,
                "status": "queued",
                "created_at": now,
                "updated_at": now,
                "attempts": 0,
                "lease_expires_at": None,
                "last_error": None,
                "result_title": None,
            }
            transaction.set(ref, data)
            return self._from_doc(job_id, data)

        return await _create(self._client.transaction())

    async def get_job(self, *, user_id: str, job_id: str) -> JobRecord | None:
        snap = await self._job_ref(user_id, job_id).get()
        if not snap.exists:
            return None
        return self._from_doc(job_id, snap.to_dict() or {})

    async def claim_job(
        self,
        *,
        user_id: str,
        job_id: str,
        lease_seconds: int = 180,
        max_attempts: int | None = None,
        consume_attempt: bool = True,
    ) -> JobRecord | None:
        ref = self._job_ref(user_id, job_id)

        @firestore.async_transactional
        async def _claim(transaction: firestore.AsyncTransaction) -> JobRecord | None:
            snap = await ref.get(transaction=transaction)
            if not snap.exists:
                return None
            data = snap.to_dict() or {}
            record = self._from_doc(job_id, data)
            now = datetime.now(UTC)
            if record.status == "succeeded":
                return None
            if (
                record.status == "running"
                and record.lease_expires_at is not None
                and record.lease_expires_at > now
            ):
                return None
            exhausted = max_attempts is not None and record.attempts >= max_attempts
            attempts = record.attempts + int(consume_attempt and not exhausted)
            lease_expires = now + timedelta(seconds=lease_seconds)
            token = uuid.uuid4().hex
            transaction.update(
                ref,
                {
                    "status": "running",
                    "attempts": attempts,
                    "attempts_exhausted": exhausted,
                    "updated_at": now,
                    "lease_expires_at": lease_expires,
                    "last_error": None,
                    "fence_token": token,
                },
            )
            return record.model_copy(
                update={
                    "status": "running",
                    "attempts": attempts,
                    "attempts_exhausted": exhausted,
                    "updated_at": now,
                    "lease_expires_at": lease_expires,
                    "last_error": None,
                    "fence_token": token,
                }
            )

        return await _claim(self._client.transaction())

    async def renew_lease(
        self,
        *,
        user_id: str,
        job_id: str,
        fence_token: str,
        lease_seconds: int = 180,
    ) -> bool:
        ref = self._job_ref(user_id, job_id)

        @firestore.async_transactional
        async def _renew(transaction: firestore.AsyncTransaction) -> bool:
            snap = await ref.get(transaction=transaction)
            if not snap.exists:
                return False
            data = snap.to_dict() or {}
            if data.get("fence_token") != fence_token or data.get("status") != "running":
                return False
            now = datetime.now(UTC)
            transaction.update(
                ref,
                {
                    "lease_expires_at": now + timedelta(seconds=lease_seconds),
                    "updated_at": now,
                },
            )
            return True

        return await _renew(self._client.transaction())

    async def requeue_job(self, *, user_id: str, job_id: str) -> JobRecord:
        ref = self._job_ref(user_id, job_id)

        @firestore.async_transactional
        async def _requeue(transaction: firestore.AsyncTransaction) -> JobRecord:
            snap = await ref.get(transaction=transaction)
            if not snap.exists:
                raise KeyError(f"job not found: {job_id}")
            data = snap.to_dict() or {}
            existing = self._from_doc(job_id, data)
            if existing.status == "succeeded":
                return existing
            now = datetime.now(UTC)
            if (
                existing.status == "running"
                and existing.lease_expires_at is not None
                and existing.lease_expires_at > now
            ):
                return existing
            updates: dict[str, object] = {
                "status": "queued",
                "updated_at": now,
                "lease_expires_at": None,
                "last_error": None,
            }
            transaction.update(ref, updates)
            return self._from_doc(job_id, {**data, **updates})

        return await _requeue(self._client.transaction())

    async def complete_job(
        self,
        *,
        user_id: str,
        job_id: str,
        status: JobStatus,
        result_title: str | None = None,
        error: str | None = None,
        fence_token: str | None = None,
    ) -> JobRecord:
        ref = self._job_ref(user_id, job_id)

        @firestore.async_transactional
        async def _complete(transaction: firestore.AsyncTransaction) -> JobRecord:
            snap = await ref.get(transaction=transaction)
            data = snap.to_dict() or {} if snap.exists else {}
            if snap.exists:
                existing = self._from_doc(job_id, data)
                if existing.status == "succeeded":
                    return existing
                if existing.status == "running" and fence_token is None:
                    logger.warning("Refused unfenced completion of running job_id=%s", job_id)
                    return existing
                if fence_token is not None and existing.fence_token and existing.fence_token != fence_token:
                    return existing
            now = datetime.now(UTC)
            updates: dict[str, object] = {
                "status": status,
                "updated_at": now,
                "lease_expires_at": None,
                "last_error": error,
            }
            if result_title is not None:
                updates["result_title"] = result_title
            if snap.exists:
                transaction.update(ref, updates)
                merged = {**data, **updates}
            else:
                transaction.set(ref, updates, merge=True)
                merged = {**data, **updates}
            return self._from_doc(job_id, merged)

        return await _complete(self._client.transaction())

    def _outbox_ref(self, user_id: str, job_id: str) -> firestore.AsyncDocumentReference:
        safe = job_id.replace("/", "_")
        return self._client.collection("job_outbox").document(f"{user_id}__{safe}")

    async def put_outbox(self, envelope: JobEnvelope) -> None:
        await self._outbox_ref(envelope.user_id, envelope.job_id).set(
            {
                "sent": False,
                "user_id": envelope.user_id,
                "job_id": envelope.job_id,
                "envelope": envelope.model_dump(mode="json"),
                "updated_at": datetime.now(UTC),
            }
        )

    async def mark_outbox_sent(self, *, user_id: str, job_id: str) -> None:
        now = datetime.now(UTC)
        await self._outbox_ref(user_id, job_id).set(
            {
                "sent": True,
                "sent_at": now,
                "expires_at": now + timedelta(days=7),
                "updated_at": now,
            },
            merge=True,
        )

    async def list_pending_outbox(self, *, limit: int = 50) -> list[JobEnvelope]:
        query = self._client.collection("job_outbox").where("sent", "==", False).limit(limit)
        pending: list[JobEnvelope] = []
        async for snap in query.stream():
            data = snap.to_dict() or {}
            raw = data.get("envelope")
            if not isinstance(raw, dict):
                continue
            pending.append(JobEnvelope.model_validate(raw))
        return pending

    async def close(self) -> None:
        close = getattr(self._client, "close", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result
