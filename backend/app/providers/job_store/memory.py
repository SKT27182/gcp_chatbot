"""In-memory job store for local/dev/tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.schema import JobEnvelope, JobRecord, JobStatus, JobType
from app.utils.logger import get_logger

logger = get_logger(__name__)


class MemoryJobStore:
    """JobStore backed by an in-process dict."""

    def __init__(self) -> None:
        self._jobs: dict[tuple[str, str], JobRecord] = {}
        self._outbox: dict[tuple[str, str], tuple[JobEnvelope, bool]] = {}

    def _key(self, user_id: str, job_id: str) -> tuple[str, str]:
        return (user_id, job_id)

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
        key = self._key(user_id, job_id)
        existing = self._jobs.get(key)
        if existing is not None:
            return existing
        now = created_at or datetime.now(UTC)
        record = JobRecord(
            job_id=job_id,
            job_type=job_type,
            user_id=user_id,
            session_id=session_id,
            document_id=document_id,
            status="queued",
            created_at=now,
            updated_at=now,
            attempts=0,
        )
        self._jobs[key] = record
        return record

    async def get_job(self, *, user_id: str, job_id: str) -> JobRecord | None:
        return self._jobs.get(self._key(user_id, job_id))

    async def claim_job(
        self,
        *,
        user_id: str,
        job_id: str,
        lease_seconds: int = 180,
        max_attempts: int | None = None,
        consume_attempt: bool = True,
    ) -> JobRecord | None:
        key = self._key(user_id, job_id)
        record = self._jobs.get(key)
        if record is None:
            return None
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
        updated = record.model_copy(
            update={
                "status": "running",
                "attempts": attempts,
                "attempts_exhausted": exhausted,
                "updated_at": now,
                "lease_expires_at": now + timedelta(seconds=lease_seconds),
                "last_error": None,
                "fence_token": uuid.uuid4().hex,
            }
        )
        self._jobs[key] = updated
        return updated

    async def renew_lease(
        self,
        *,
        user_id: str,
        job_id: str,
        fence_token: str,
        lease_seconds: int = 180,
    ) -> bool:
        key = self._key(user_id, job_id)
        record = self._jobs.get(key)
        if record is None or record.fence_token != fence_token or record.status != "running":
            return False
        now = datetime.now(UTC)
        self._jobs[key] = record.model_copy(
            update={"lease_expires_at": now + timedelta(seconds=lease_seconds), "updated_at": now}
        )
        return True

    async def requeue_job(self, *, user_id: str, job_id: str) -> JobRecord:
        key = self._key(user_id, job_id)
        record = self._jobs.get(key)
        if record is None:
            raise KeyError(f"job not found: {job_id}")
        if record.status == "succeeded":
            return record
        now = datetime.now(UTC)
        if (
            record.status == "running"
            and record.lease_expires_at is not None
            and record.lease_expires_at > now
        ):
            return record
        updated = record.model_copy(
            update={
                "status": "queued",
                "updated_at": now,
                "lease_expires_at": None,
                "last_error": None,
                "fence_token": None,
            }
        )
        self._jobs[key] = updated
        return updated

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
        key = self._key(user_id, job_id)
        record = self._jobs.get(key)
        if record is None:
            raise KeyError(f"job not found: {job_id}")
        if record.status == "succeeded":
            return record
        if record.status == "running" and fence_token is None:
            logger.warning("Refused unfenced completion of running job_id=%s", job_id)
            return record
        if fence_token is not None and record.fence_token and record.fence_token != fence_token:
            return record
        now = datetime.now(UTC)
        updated = record.model_copy(
            update={
                "status": status,
                "updated_at": now,
                "lease_expires_at": None,
                "result_title": result_title if result_title is not None else record.result_title,
                "last_error": error,
            }
        )
        self._jobs[key] = updated
        return updated

    async def put_outbox(self, envelope: JobEnvelope) -> None:
        self._outbox[(envelope.user_id, envelope.job_id)] = (envelope, False)

    async def mark_outbox_sent(self, *, user_id: str, job_id: str) -> None:
        key = (user_id, job_id)
        existing = self._outbox.get(key)
        if existing is not None:
            self._outbox[key] = (existing[0], True)

    async def list_pending_outbox(self, *, limit: int = 50) -> list[JobEnvelope]:
        return [env for env, sent in self._outbox.values() if not sent][:limit]

    async def close(self) -> None:
        return None
