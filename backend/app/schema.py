"""Pydantic request/response models for the API (single schema module)."""

from datetime import datetime
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    app: str
    environment: str
    model: str | None = None


class AuthSessionResponse(BaseModel):
    token: str | None = None
    server_time: float
    idle_expires_at: float
    absolute_expires_at: float


class ModelInfo(BaseModel):
    id: str
    family: str
    label: str
    location: str
    multimodal: bool = True


class ModelListResponse(BaseModel):
    models: list[ModelInfo]
    default: str


# Registered backend ids. Open string so Phase 5 can add azure/aws stores
# without a schema migration of the REST contract.
VectorBackend = str
REGISTERED_VECTOR_BACKENDS: frozenset[str] = frozenset({"firestore", "vertex"})
DocumentOperation = Literal["ingest_document", "delete_document", "reindex_document"]
DocumentStatus = Literal[
    "uploading",
    "queued",
    "processing",
    "ready",
    "failed",
    "deleting",
    "delete_failed",
]
DocumentStage = Literal["chunking",
    "uploading",
    "queued",
    "parsing",
    "embedding",
    "indexing",
    "ready",
    "failed",
    "deleting",
    "delete_failed",
]
ChunkKind = Literal["text", "table", "figure"]


class VectorCleanupTarget(BaseModel):
    backend: VectorBackend
    generation: int


def document_retrievable(doc: "DocumentRecord") -> bool:
    return not doc.tombstone and (
        doc.status == "ready" or (
            doc.status in ("queued", "processing")
            and doc.operation_type == "reindex_document" and doc.chunk_count > 0
        )
    )


def default_stage(status: DocumentStatus) -> DocumentStage:
    if status == "processing":
        return "parsing"
    return status


def default_progress(status: DocumentStatus) -> int:
    if status == "ready":
        return 100
    if status == "processing":
        return 10
    return 0


def document_update_fields(
    *,
    status: DocumentStatus | None = None,
    stage: DocumentStage | None = None,
    progress: int | None = None,
    progress_current: int | None = None,
    progress_total: int | None = None,
    chunk_count: int | None = None,
    error_code: str | None = None,
    vector_backend: VectorBackend | None = None,
    size_bytes: int | None = None,
    generation: int | None = None,
    tombstone: bool | None = None,
    pending_vector_backend: VectorBackend | None = None,
    pending_generation: int | None = None,
    operation_id: str | None = None,
    operation_type: DocumentOperation | None = None,
    pending_job_id: str | None = None,
    reindex_error_code: str | None = None,
    truncated: bool | None = None,
    source_page_count: int | None = None,
    indexed_page_count: int | None = None,
    truncation_reason: str | None = None,
    clear_pending: bool = False,
    generation_counter: int | None = None,
    parse_cache_version: int | None = None,
    chunking_revision: int | None = None,
    failure_retryable: bool | None = None,
    failed_operation_type: DocumentOperation | None = None,
    cleanup_targets: list[VectorCleanupTarget] | None = None,
    cleanup_pending: bool | None = None,
    status_version: int | None = None,
    now: datetime,
) -> dict[str, object]:
    """Build Firestore/memory patch fields for a document row."""
    resolved_stage = stage
    resolved_progress = progress
    if status is not None and resolved_stage is None:
        resolved_stage = default_stage(status)
        if resolved_progress is None:
            resolved_progress = default_progress(status)
    updates: dict[str, object] = {"updated_at": now}
    if parse_cache_version is not None:
        updates["parse_cache_version"] = parse_cache_version
    if chunking_revision is not None:
        updates["chunking_revision"] = chunking_revision
    if generation_counter is not None:
        updates["generation_counter"] = generation_counter
    if failure_retryable is not None:
        updates["failure_retryable"] = failure_retryable
    if failed_operation_type is not None or status in ("queued", "processing", "ready"):
        updates["failed_operation_type"] = failed_operation_type
    if cleanup_pending is not None:
        updates["cleanup_pending"] = cleanup_pending
    if cleanup_targets is not None:
        updates["cleanup_targets"] = [target.model_dump() for target in cleanup_targets]
    if status is not None:
        updates["status"] = status
    if resolved_stage is not None:
        updates["stage"] = resolved_stage
        updates["progress_current"] = progress_current
        updates["progress_total"] = progress_total
    if resolved_progress is not None:
        updates["progress"] = resolved_progress
    elif progress is not None:
        updates["progress"] = progress
    if chunk_count is not None:
        updates["chunk_count"] = chunk_count
    if error_code is not None or status in ("ready", "queued", "processing"):
        updates["error_code"] = error_code
    if vector_backend is not None:
        updates["vector_backend"] = vector_backend
    if size_bytes is not None:
        updates["size_bytes"] = size_bytes
    if generation is not None:
        updates["generation"] = generation
    if tombstone is not None:
        updates["tombstone"] = tombstone
    if pending_vector_backend is not None:
        updates["pending_vector_backend"] = pending_vector_backend
    if pending_generation is not None:
        updates["pending_generation"] = pending_generation
    if operation_id is not None:
        updates["operation_id"] = operation_id
    if operation_type is not None:
        updates["operation_type"] = operation_type
    if pending_job_id is not None:
        updates["pending_job_id"] = pending_job_id
    if (
        reindex_error_code is not None
        or status in ("queued", "processing")
        or (status == "ready" and clear_pending)
    ):
        updates["reindex_error_code"] = reindex_error_code
    if truncated is not None:
        updates["truncated"] = truncated
    if source_page_count is not None:
        updates["source_page_count"] = source_page_count
    if indexed_page_count is not None:
        updates["indexed_page_count"] = indexed_page_count
    if truncation_reason is not None:
        updates["truncation_reason"] = truncation_reason
    if clear_pending:
        updates.update(
            {
                "pending_vector_backend": None,
                "pending_generation": None,
                "operation_id": None,
                "operation_type": None,
                "pending_job_id": None,
            }
        )
    if status_version is not None:
        updates["status_version"] = status_version
    return updates


class RagOptions(BaseModel):
    """Per-request RAG scope. Omit to use the user's stored settings."""

    enabled: bool = True
    backend: VectorBackend | None = None
    document_ids: list[str] | None = None


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    session_id: str | None = Field(
        default=None,
        description="Existing session id; omit to start a new conversation.",
    )
    model: str | None = Field(
        default=None,
        description="Allowlisted vertex_ai/gemini-* model id. Omit to use the server default.",
    )
    turn_id: str | None = Field(default=None, min_length=8, max_length=128)
    rag: RagOptions | None = None


class Citation(BaseModel):
    source_number: int = Field(default=1, ge=1)
    document_id: str
    filename: str
    chunk_id: str
    ordinal: int
    kind: ChunkKind = "text"
    snippet: str = ""
    page: int | None = None
    image_path: str | None = None
    image_url: str | None = None
    score: float | None = None


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    citations: list[Citation] = Field(default_factory=list)
    documents_used: bool = False


class ChatMessage(BaseModel):
    message_id: str | None = None
    role: Literal["user", "assistant", "system"]
    content: str
    created_at: datetime | None = None
    citations: list[Citation] | None = None


class SessionHistoryResponse(BaseModel):
    session_id: str
    messages: list[ChatMessage]
    rag_document_ids: list[str] = Field(default_factory=list)


class SessionSummary(BaseModel):
    session_id: str
    title: str
    preview: str = ""
    updated_at: datetime | None = None
    title_source: Literal["fallback", "llm"] | None = None


class SessionListResponse(BaseModel):
    sessions: list[SessionSummary]


class SessionRagScope(BaseModel):
    document_ids: list[str] = Field(default_factory=list, max_length=25)


class ImagePart(BaseModel):
    """In-memory image attached to a Gemini chat turn (not persisted)."""

    data: bytes
    mime_type: str


JobType = Literal[
    "generate_session_title",
    "ingest_document",
    "delete_document",
    "reindex_document",
]
JobStatus = Literal["queued", "running", "succeeded", "failed"]


class GenerateSessionTitlePayload(BaseModel):
    """Payload for a one-shot session title generation job."""

    session_id: str


class DocumentJobPayload(BaseModel):
    """Payload for ingest / delete / reindex document jobs."""

    document_id: str
    vector_backend: VectorBackend = "firestore"
    source_backend: VectorBackend | None = None
    generation: int = 1
    operation_id: str | None = None


class JobEnvelope(BaseModel):
    """Versioned, portable job message published to the queue."""

    schema_version: Literal[1] = 1
    job_id: str
    job_type: JobType
    user_id: str
    payload: GenerateSessionTitlePayload | DocumentJobPayload
    created_at: datetime
    requested_at: datetime | None = None
    request_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _coerce_payload(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        job_type = data.get("job_type")
        payload = data.get("payload")
        if not isinstance(payload, dict):
            return data
        if job_type == "generate_session_title":
            data = {**data, "payload": GenerateSessionTitlePayload.model_validate(payload)}
        elif job_type in ("ingest_document", "delete_document", "reindex_document"):
            data = {**data, "payload": DocumentJobPayload.model_validate(payload)}
        return data

    @property
    def session_id(self) -> str | None:
        if isinstance(self.payload, GenerateSessionTitlePayload):
            return self.payload.session_id
        return None

    @property
    def document_id(self) -> str | None:
        if isinstance(self.payload, DocumentJobPayload):
            return self.payload.document_id
        return None


class JobRecord(BaseModel):
    """Persisted job status used for leases and idempotent processing."""

    job_id: str
    job_type: JobType
    user_id: str
    session_id: str | None = None
    document_id: str | None = None
    status: JobStatus
    created_at: datetime
    updated_at: datetime
    attempts: int = 0
    attempts_exhausted: bool = False
    lease_expires_at: datetime | None = None
    last_error: str | None = None
    result_title: str | None = None
    fence_token: str | None = None


class JobStatusResponse(BaseModel):
    job_id: str
    job_type: JobType
    status: JobStatus
    document_id: str | None = None
    session_id: str | None = None
    attempts: int = 0
    last_error: str | None = None
    updated_at: datetime | None = None


class RagBackendInfo(BaseModel):
    id: VectorBackend
    label: str
    default: bool = False
    available: bool = True


class RagBackendListResponse(BaseModel):
    backends: list[RagBackendInfo]
    default: VectorBackend = "firestore"


ChunkingStrategy = Literal["fixed", "recursive", "paragraph", "sentence", "semantic"]


class ChunkingSettings(BaseModel):
    strategy: ChunkingStrategy = "recursive"
    chunk_size: int = Field(default=512, ge=64, le=4096)
    chunk_overlap: int = Field(default=50, ge=0)

    @model_validator(mode="after")
    def validate_overlap(self) -> "ChunkingSettings":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("Overlap must be smaller than chunk size")
        return self


class RagSettings(BaseModel):
    chunking: ChunkingSettings = Field(default_factory=ChunkingSettings)
    chunking_revision: int = 0
    rebuild_pending: bool = False
    enabled: bool = True
    default_backend: VectorBackend = "firestore"

    @model_validator(mode="after")
    def _migrate_backend(self) -> "RagSettings":
        if self.default_backend not in REGISTERED_VECTOR_BACKENDS:
            return self.model_copy(update={"default_backend": "firestore"})
        return self


class RagSettingsUpdate(BaseModel):
    chunking: ChunkingSettings | None = None
    enabled: bool | None = None
    default_backend: VectorBackend | None = None


class DocumentRecord(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    document_id: str
    user_id: str
    filename: str
    mime_type: str
    size_bytes: int
    checksum_sha256: str
    status: DocumentStatus
    stage: DocumentStage = "uploading"
    progress: int = Field(default=0, ge=0, le=100)
    progress_current: int | None = None
    progress_total: int | None = None
    vector_backend: VectorBackend = "firestore"
    chunk_count: int = 0
    generation: int = 1
    generation_counter: int = 1
    parse_cache_version: int = 0
    chunking_revision: int | None = None
    failure_retryable: bool = False
    failed_operation_type: DocumentOperation | None = None
    cleanup_pending: bool = False
    cleanup_targets: list[VectorCleanupTarget] = Field(default_factory=list)
    status_version: int = 0
    tombstone: bool = False
    pending_vector_backend: VectorBackend | None = None
    pending_generation: int | None = None
    operation_id: str | None = None
    operation_type: DocumentOperation | None = None
    pending_job_id: str | None = None
    reindex_error_code: str | None = None
    truncated: bool = False
    source_page_count: int | None = None
    indexed_page_count: int | None = None
    truncation_reason: str | None = None
    error_code: str | None = None
    source_uri: str = Field(validation_alias=AliasChoices("source_uri", "gcs_uri"))
    created_at: datetime
    updated_at: datetime


class DocumentFileResponse(BaseModel):
    url: str
    expires_in_seconds: int
    filename: str
    mime_type: str


class DocumentChunk(BaseModel):
    chunk_id: str
    document_id: str
    ordinal: int
    kind: ChunkKind = "text"
    text: str = ""
    page: int | None = None
    image_path: str | None = None
    token_count: int | None = None
    heading_path: list[str] = Field(default_factory=list)


class ParsedDocument(BaseModel):
    """Parser output before embedding / vector upsert."""

    chunks: list[DocumentChunk]
    blocks: list[DocumentChunk] = Field(default_factory=list)
    page_count: int | None = None
    source_page_count: int | None = None
    indexed_page_count: int | None = None
    truncated: bool = False
    truncation_reason: str | None = None
    figure_bytes: dict[str, bytes] = Field(default_factory=dict)
    figure_mime: dict[str, str] = Field(default_factory=dict)


class DocumentListResponse(BaseModel):
    documents: list[DocumentRecord]
    next_cursor: str | None = None


class DocumentUploadRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    mime_type: str
    size_bytes: int = Field(..., gt=0)
    checksum_sha256: str = Field(..., min_length=64, max_length=64)
    vector_backend: VectorBackend | None = None


class DocumentUploadResponse(BaseModel):
    document_id: str
    upload_url: str
    headers: dict[str, str] = Field(default_factory=dict)
    expires_in_seconds: int
    already_indexed: bool = False


class DocumentCompleteRequest(BaseModel):
    checksum_sha256: str | None = None


class DocumentReindexRequest(BaseModel):
    vector_backend: VectorBackend


class DocumentRetryRequest(BaseModel):
    vector_backend: VectorBackend | None = None


ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "text/html",
        "text/markdown",
        "text/plain",
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/avif",
    }
)
_MIME_FROM_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".html": "text/html",
    ".htm": "text/html",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".avif": "image/avif",
}


def infer_mime_type(filename: str, mime_type: str) -> str:
    """Prefer a real Content-Type; fall back to the file extension (browsers omit .md)."""
    cleaned = mime_type.lower().strip()
    if cleaned in ALLOWED_MIME_TYPES:
        return cleaned
    if cleaned in ("image/jpg", "image/pjpeg"):
        return "image/jpeg"
    if cleaned in ("text/x-markdown", "text/x-web-markdown"):
        return "text/markdown"
    ext = ""
    if "." in filename:
        ext = "." + filename.rsplit(".", 1)[-1].lower()
    return _MIME_FROM_EXT.get(ext, cleaned)
IMAGE_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/avif",
    }
)
DOCAI_MIME_TYPES: frozenset[str] = frozenset({"application/pdf", "text/html"})
TEXT_MIME_TYPES: frozenset[str] = frozenset({"text/markdown", "text/plain"})

SAFE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "unsupported_mime",
        "too_large",
        "too_many_pages",
        "empty_document",
        "checksum_mismatch",
        "parse_failed",
        "parse_cache_invalid",
        "parse_unavailable",
        "quota_exceeded",
        "document_deleted",
        "document_not_found",
        "backend_unavailable",
        "enqueue_failed",
        "delete_failed",
        "index_failed",
        "rate_limited",
        "invalid_utf8",
        "retry_not_allowed",
        "cleanup_pending",
        "document_conflict",
        "document_busy",
        "backend_required",
        "attempts_exhausted",
    }
)

TRANSIENT_ERROR_CODES: frozenset[str] = frozenset(
    {"quota_exceeded", "parse_unavailable", "rate_limited", "parse_failed", "index_failed", "enqueue_failed", "attempts_exhausted"}
)


class DocumentError(Exception):
    """Typed document/RAG failure with a client-safe code."""

    def __init__(self, code: str, *, permanent: bool | None = None) -> None:
        super().__init__(code)
        self.code = code if code in SAFE_ERROR_CODES else "parse_failed"
        if permanent is None:
            self.permanent = self.code not in TRANSIENT_ERROR_CODES
        else:
            self.permanent = permanent
