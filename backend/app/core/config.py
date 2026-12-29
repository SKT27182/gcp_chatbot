"""Application settings loaded from repo-root .env via pydantic-settings."""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py → repo root is parents[3]
_REPO_ROOT = Path(__file__).resolve().parents[3]
_ROOT_ENV = _REPO_ROOT / ".env"

_LOCAL_CORS_ORIGINS = (
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
)


class Settings(BaseSettings):
    """Runtime configuration for the chatbot API."""

    model_config = SettingsConfigDict(
        env_file=_ROOT_ENV if _ROOT_ENV.is_file() else None,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "gcp-chatbot-api"
    environment: str = "local"
    log_level: str = "INFO"
    cloud_provider: str = "gcp"
    # auto: memory in tests / when a feature is off; gcp adapters otherwise.
    adapter_family: str = "auto"

    host: str = "0.0.0.0"
    port: int = 8000

    # Optional extras only (localhost + *.web.app from project id are automatic)
    cors_allowed_origins: str = Field(
        default="",
        validation_alias=AliasChoices("CORS_ALLOWED_ORIGINS", "CORS_ORIGINS"),
    )

    # LiteLLM — vertex_ai/* uses ADC (no API key). gemini/* / openai/* use LITELLM_API_KEY.
    litellm_model: str = "vertex_ai/gemini-3.5-flash-lite"
    litellm_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("LITELLM_API_KEY", "GEMINI_API_KEY"),
    )
    litellm_base_url: str = ""

    # Path to GCP service account JSON (Firestore + optional vertex_ai/*)
    google_application_credentials: str = ""

    gcp_project_id: str = ""
    # Optional override when Firebase project id differs from GCP project id
    firebase_project_id: str = ""
    # When True, skip Firebase Admin init (tests override get_current_user)
    auth_disabled: bool = False

    gcp_region: str = "asia-south1"
    # Vertex generateContent location — gemini-3.5-flash-lite requires "global"
    gcp_location: str = "global"

    # GCP Billing attribution — match Terraform labels.app / labels.env
    # Used as Vertex generateContent request labels when LITELLM_MODEL=vertex_ai/*
    cost_label_app: str = "chatbot"

    chat_history_limit: int = 20
    firestore_database: str = "(default)"

    # Phase 3 — async title jobs via Pub/Sub (disabled locally unless explicitly enabled)
    jobs_enabled: bool = False
    pubsub_topic: str = ""
    job_lease_seconds: int = 180

    # Phase 4 — RAG (disabled locally unless explicitly enabled)
    documents_enabled: bool = False
    document_pubsub_topic: str = ""
    document_job_lease_seconds: int = 780
    document_worker_timeout_seconds: int = 450
    gcs_documents_bucket: str = ""
    document_ai_processor: str = ""
    document_ai_location: str = "us"
    embedding_model: str = "vertex_ai/gemini-embedding-2"
    embedding_dimensions: int = 768
    vertex_vector_index: str = ""
    vertex_vector_index_endpoint: str = ""
    vertex_vector_public_endpoint_domain: str = ""
    vertex_vector_deployed_index_id: str = ""
    rag_top_k: int = 8
    rag_max_figures: int = 3
    rag_min_score: float = 0.0
    rag_max_per_document: int = 3
    vertex_text_max_chars: int = 10000
    max_document_bytes: int = 10 * 1024 * 1024
    max_pdf_bytes: int = 100 * 1024 * 1024
    max_pdf_pages: int = 15
    # Timeout budget for Layout Parser slices (not a hard reject). Longer PDFs
    # are truncated to this many pages; ingest also stops at max_chunks_per_doc.
    max_pdf_total_pages: int = 400
    docai_max_bytes: int = 20 * 1024 * 1024
    max_docs_per_user: int = 25
    max_user_bytes: int = 100 * 1024 * 1024
    max_chunks_per_doc: int = 1000
    signed_url_ttl_seconds: int = 900
    sse_max_seconds: int = 240
    sse_heartbeat_seconds: int = 15
    rate_limit_per_second: float = 5.0
    rate_limit_burst: int = 20
    embedding_concurrency: int = 4
    adapter_timeout_seconds: float = 60.0

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> str:
        if isinstance(value, str):
            return value.upper()
        return "INFO"

    @field_validator("firestore_database", mode="before")
    @classmethod
    def normalize_firestore_database(cls, value: object) -> object:
        # Unquoted FIRESTORE_DATABASE=(default) in .env becomes bash array → "default"
        if value is None:
            return "(default)"
        if isinstance(value, (list, tuple)) and value:
            value = value[0]
        if isinstance(value, str):
            cleaned = value.strip().strip('"').strip("'")
            if cleaned in ("", "default"):
                return "(default)"
            return cleaned
        return value

    @model_validator(mode="after")
    def _validate_ranges(self) -> "Settings":
        checks: list[tuple[str, bool]] = [
            ("embedding_dimensions", self.embedding_dimensions > 0),
            ("rag_top_k", self.rag_top_k > 0),
            ("rag_max_figures", self.rag_max_figures >= 0),
            ("rag_min_score", 0.0 <= self.rag_min_score <= 1.0),
            ("rag_max_per_document", self.rag_max_per_document >= 0),
            ("max_document_bytes", self.max_document_bytes > 0),
            ("max_pdf_bytes", self.max_pdf_bytes > 0),
            ("max_pdf_pages", self.max_pdf_pages > 0),
            ("max_pdf_total_pages", self.max_pdf_total_pages > 0),
            ("docai_max_bytes", self.docai_max_bytes > 0),
            ("max_docs_per_user", self.max_docs_per_user > 0),
            ("max_user_bytes", self.max_user_bytes > 0),
            ("max_chunks_per_doc", self.max_chunks_per_doc > 0),
            ("signed_url_ttl_seconds", self.signed_url_ttl_seconds > 0),
            ("job_lease_seconds", self.job_lease_seconds > 0),
            ("document_job_lease_seconds", self.document_job_lease_seconds > 0),
            ("document_worker_timeout_seconds", self.document_worker_timeout_seconds > 0),
            ("sse_max_seconds", self.sse_max_seconds > 0),
            ("embedding_concurrency", self.embedding_concurrency > 0),
            ("adapter_timeout_seconds", self.adapter_timeout_seconds > 0),
        ]
        bad = [name for name, ok in checks if not ok]
        if bad:
            raise ValueError(f"invalid settings: {', '.join(bad)}")
        if self.cloud_provider not in ("gcp", "azure", "aws"):
            raise ValueError("cloud_provider must be gcp, azure, or aws")
        if self.adapter_family not in ("auto", "memory", "gcp"):
            raise ValueError("adapter_family must be auto, memory, or gcp")
        if self.document_worker_timeout_seconds >= self.document_job_lease_seconds:
            raise ValueError(
                "document_worker_timeout_seconds must be less than document_job_lease_seconds"
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        """Localhost + Firebase Hosting URLs from project id + optional extras."""
        origins = list(_LOCAL_CORS_ORIGINS)

        for project_id in (self.firebase_project_id, self.gcp_project_id):
            pid = project_id.strip()
            if not pid:
                continue
            for host in (f"https://{pid}.web.app", f"https://{pid}.firebaseapp.com"):
                if host not in origins:
                    origins.append(host)

        for origin in self.cors_allowed_origins.split(","):
            clean = origin.strip()
            if clean and clean not in origins:
                origins.append(clean)

        return origins

    @property
    def billing_labels(self) -> dict[str, str]:
        """Labels for Vertex AI chat request billing (env / app / service=llm)."""
        return self.billing_labels_for("llm")

    def billing_labels_for(self, service: str) -> dict[str, str]:
        """Labels for Vertex AI request billing (env / app / service)."""
        return {
            "env": self.environment.lower(),
            "app": self.cost_label_app.lower(),
            "service": service,
        }

    def max_upload_bytes(self, mime_type: str) -> int:
        if mime_type == "application/pdf":
            return self.max_pdf_bytes
        return self.max_document_bytes

    @property
    def vertex_vector_configured(self) -> bool:
        return bool(
            self.vertex_vector_index.strip()
            and self.vertex_vector_index_endpoint.strip()
            and self.vertex_vector_public_endpoint_domain.strip()
            and self.vertex_vector_deployed_index_id.strip()
        )


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
