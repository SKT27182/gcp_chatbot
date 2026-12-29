"""Document / RAG routes."""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.auth.deps import get_current_user, signed_url_lifetime
from app.auth.stream import guard_stream
from app.auth.models import AuthUser
from app.schema import (
    DocumentCompleteRequest,
    DocumentError,
    DocumentFileResponse,
    DocumentListResponse,
    DocumentRecord,
    DocumentReindexRequest,
    DocumentRetryRequest,
    DocumentUploadRequest,
    DocumentUploadResponse,
    JobStatusResponse,
    RagBackendListResponse,
    RagSettings,
    RagSettingsUpdate,
)
from app.services.document_service import DocumentService

def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def _doc_fingerprint(doc: DocumentRecord) -> str:
    return (
        f"{doc.updated_at.isoformat() if doc.updated_at else ''}|"
        f"{doc.status}|{doc.stage}|{doc.progress}|{doc.progress_current}|"
        f"{doc.progress_total}|{doc.error_code}|{doc.chunk_count}|"
        f"{doc.failure_retryable}|{doc.failed_operation_type}|{doc.cleanup_pending}"
    )

router = APIRouter(tags=["documents"])


def _rate_limit(request: Request, user: AuthUser) -> None:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None and not limiter.allow(user.uid):
        raise HTTPException(status_code=429, detail="rate_limited")


def _http_for(exc: DocumentError) -> HTTPException:
    status = {
        "unsupported_mime": 400,
        "too_large": 400,
        "too_many_pages": 400,
        "empty_document": 400,
        "checksum_mismatch": 400,
        "document_not_found": 404,
        "document_deleted": 409,
        "backend_unavailable": 400,
        "quota_exceeded": 429,
        "parse_failed": 400,
        "parse_unavailable": 503,
        "enqueue_failed": 503,
        "delete_failed": 409,
        "rate_limited": 429,
        "retry_not_allowed": 409,
        "cleanup_pending": 409,
        "document_conflict": 409,
        "document_busy": 409,
    }.get(exc.code, 400)
    return HTTPException(status_code=status, detail=exc.code)


@router.get("/rag/backends", response_model=RagBackendListResponse)
async def list_backends(
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> RagBackendListResponse:
    _ = user
    service: DocumentService = request.app.state.document_service
    return service.list_backends()


@router.get("/rag/settings", response_model=RagSettings)
async def get_rag_settings(
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> RagSettings:
    service: DocumentService = request.app.state.document_service
    return await service.get_settings(user_id=user.uid)


@router.put("/rag/settings", response_model=RagSettings)
async def put_rag_settings(
    payload: RagSettingsUpdate,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> RagSettings:
    _rate_limit(request, user)
    service: DocumentService = request.app.state.document_service
    try:
        return await service.put_settings(user_id=user.uid, update=payload)
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.post("/documents/uploads", response_model=DocumentUploadResponse)
async def start_upload(
    payload: DocumentUploadRequest,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> DocumentUploadResponse:
    _rate_limit(request, user)
    service: DocumentService = request.app.state.document_service
    try:
        return await service.start_upload(user_id=user.uid, request=payload, max_url_ttl=signed_url_lifetime(user))
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.post("/documents/{document_id}/complete", response_model=DocumentRecord)
async def complete_upload(
    document_id: str,
    request: Request,
    payload: DocumentCompleteRequest | None = None,
    user: AuthUser = Depends(get_current_user),
) -> DocumentRecord:
    _rate_limit(request, user)
    service: DocumentService = request.app.state.document_service
    try:
        return await service.complete_upload(
            user_id=user.uid,
            document_id=document_id,
            request=payload,
        )
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.get("/documents", response_model=DocumentListResponse)
async def list_documents(
    request: Request,
    user: AuthUser = Depends(get_current_user),
    limit: int = Query(default=100, ge=1, le=200),
    cursor: str | None = Query(default=None),
) -> DocumentListResponse:
    service: DocumentService = request.app.state.document_service
    docs = await service.list_documents(user_id=user.uid, limit=limit + 1, cursor=cursor)
    next_cursor = None
    if len(docs) > limit:
        next_cursor = docs[limit - 1].document_id
        docs = docs[:limit]
    return DocumentListResponse(documents=docs, next_cursor=next_cursor)


@router.get("/documents/events")
async def document_events(
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> StreamingResponse:
    service: DocumentService = request.app.state.document_service

    async def event_generator():
        docs = await service.list_documents(user_id=user.uid)
        fingerprints = {doc.document_id: _doc_fingerprint(doc) for doc in docs}
        yield _sse(
            {
                "type": "snapshot",
                "documents": [doc.model_dump(mode="json") for doc in docs],
            }
        )
        ticks = 0
        started = time.monotonic()
        max_seconds = request.app.state.settings.sse_max_seconds
        while True:
            if await request.is_disconnected():
                break
            if time.monotonic() - started > max_seconds:
                yield ": timeout\n\n"
                break
            await asyncio.sleep(2)
            if await request.is_disconnected():
                break
            latest = await service.list_documents(user_id=user.uid)
            seen: set[str] = set()
            for doc in latest:
                seen.add(doc.document_id)
                fp = _doc_fingerprint(doc)
                if fingerprints.get(doc.document_id) != fp:
                    fingerprints[doc.document_id] = fp
                    yield _sse({"type": "document", "document": doc.model_dump(mode="json")})
            for stale_id in [doc_id for doc_id in fingerprints if doc_id not in seen]:
                fingerprints.pop(stale_id, None)
                yield _sse({"type": "deleted", "document_id": stale_id})
            ticks += 1
            if ticks % 15 == 0:
                yield ": ping\n\n"

    return StreamingResponse(
        guard_stream(request, user, event_generator()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/documents/{document_id}", response_model=DocumentRecord)
async def get_document(
    document_id: str,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> DocumentRecord:
    service: DocumentService = request.app.state.document_service
    try:
        return await service.get_document(user_id=user.uid, document_id=document_id)
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.get("/documents/{document_id}/file", response_model=DocumentFileResponse)
async def get_document_file(
    document_id: str,
    request: Request,
    disposition: str = Query(default="inline"),
    user: AuthUser = Depends(get_current_user),
) -> DocumentFileResponse:
    if disposition not in ("inline", "attachment"):
        raise HTTPException(status_code=400, detail="invalid_disposition")
    service: DocumentService = request.app.state.document_service
    try:
        return await service.sign_file(
            user_id=user.uid,
            document_id=document_id,
            disposition=disposition,
            max_url_ttl=signed_url_lifetime(user),
        )
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.get(
    "/documents/{document_id}/figures/{ordinal}",
    response_model=DocumentFileResponse,
)
async def get_document_figure(
    document_id: str,
    ordinal: int,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> DocumentFileResponse:
    if ordinal < 0:
        raise HTTPException(status_code=400, detail="invalid_ordinal")
    service: DocumentService = request.app.state.document_service
    try:
        return await service.sign_figure(
            user_id=user.uid,
            document_id=document_id,
            ordinal=ordinal,
            max_url_ttl=signed_url_lifetime(user),
        )
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.delete("/documents/{document_id}", response_model=DocumentRecord)
async def delete_document(
    document_id: str,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> DocumentRecord:
    service: DocumentService = request.app.state.document_service
    try:
        return await service.delete_document(user_id=user.uid, document_id=document_id)
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.post("/documents/{document_id}/reindex", response_model=DocumentRecord)
async def reindex_document(
    document_id: str,
    payload: DocumentReindexRequest,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> DocumentRecord:
    _rate_limit(request, user)
    service: DocumentService = request.app.state.document_service
    try:
        return await service.reindex(
            user_id=user.uid,
            document_id=document_id,
            request=payload,
        )
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.post("/documents/{document_id}/retry", response_model=DocumentRecord)
async def retry_document(document_id: str, request: Request, payload: DocumentRetryRequest,
                         user: AuthUser = Depends(get_current_user)) -> DocumentRecord:
    _rate_limit(request, user)
    try:
        return await request.app.state.document_service.retry(user_id=user.uid, document_id=document_id, request=payload)
    except DocumentError as exc:
        raise _http_for(exc) from exc


@router.post("/documents/reconcile")
async def reconcile_documents(
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> dict[str, int]:
    reconciler = request.app.state.document_reconciler
    return await reconciler.run(user_id=user.uid)


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job(
    job_id: str,
    request: Request,
    user: AuthUser = Depends(get_current_user),
) -> JobStatusResponse:
    service: DocumentService = request.app.state.document_service
    try:
        return await service.get_job(user_id=user.uid, job_id=job_id)
    except DocumentError as exc:
        raise _http_for(exc) from exc
