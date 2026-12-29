"""Job store protocol — cloud-agnostic job status / lease interface."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from app.schema import JobEnvelope, JobRecord, JobStatus, JobType


@runtime_checkable
class JobStore(Protocol):
    """Persist job status for idempotent worker processing."""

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
        """Create a queued job if missing; return existing record if already present."""
        ...

    async def get_job(self, *, user_id: str, job_id: str) -> JobRecord | None:
        """Return a job record or None."""
        ...

    async def claim_job(
        self,
        *,
        user_id: str,
        job_id: str,
        lease_seconds: int = 180,
        max_attempts: int | None = None,
        consume_attempt: bool = True,
    ) -> JobRecord | None:
        """Atomically claim a job for processing.

        Returns the claimed record (with fence_token), or None if already succeeded / leased.
        """
        ...

    async def renew_lease(
        self,
        *,
        user_id: str,
        job_id: str,
        fence_token: str,
        lease_seconds: int = 180,
    ) -> bool:
        """Extend a live lease. Returns False if the fence token does not match."""
        ...

    async def requeue_job(self, *, user_id: str, job_id: str) -> JobRecord:
        """Move a failed or stranded job back to queued.

        Succeeded jobs and jobs with a live lease are left unchanged.
        """
        ...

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
        """Mark a job terminal (succeeded/failed). Already-succeeded jobs are left unchanged.

        When fence_token is provided, a mismatch is a no-op (stale worker).
        """
        ...

    async def put_outbox(self, envelope: JobEnvelope) -> None:
        """Persist an unpublished job envelope (transactional outbox)."""
        ...

    async def mark_outbox_sent(self, *, user_id: str, job_id: str) -> None:
        """Mark an outbox row as published."""
        ...

    async def list_pending_outbox(self, *, limit: int = 50) -> list[JobEnvelope]:
        """Return unpublished outbox envelopes for the reconciler."""
        ...

    async def close(self) -> None: ...
