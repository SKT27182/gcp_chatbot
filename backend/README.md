# FastAPI backend (Phase 4: RAG + SSE + Firebase Auth + Pub/Sub workers)

Config comes from the **repo-root** `.env` (see `docs/development.md`).

## Required secrets / config

| Variable | Purpose |
|----------|---------|
| `LITELLM_API_KEY` | API key for non-Vertex LiteLLM models (`gemini/*`, OpenRouter, etc.) |
| `LITELLM_MODEL` | Title-job / omitted-chat default, e.g. `vertex_ai/gemini-3.5-flash-lite` |
| `LITELLM_BASE_URL` | Optional custom LiteLLM / OpenAI-compatible base URL |
| `GCP_PROJECT_ID` | Firestore + Vertex + Firebase Admin + Pub/Sub project |
| `FIREBASE_PROJECT_ID` | Optional override when Firebase project id differs |
| `GOOGLE_APPLICATION_CREDENTIALS` | Optional absolute path to SA JSON (else ADC) |
| `JOBS_ENABLED` | Local title-job publish only (Cloud Run always `true` via Terraform; not forwarded on deploy) |
| `PUBSUB_TOPIC` | Local topic id (Cloud Run uses Terraform `chat-jobs`) |
| `JOB_LEASE_SECONDS` | Local worker lease duration (Cloud Run uses Terraform `180`) |
| `DOCUMENTS_ENABLED` | Local RAG only (Cloud Run always `true` via Terraform; not forwarded on deploy) |
| `DOCUMENT_WORKER_TIMEOUT_SECONDS` | End-to-end ingest/delete deadline; production is 450s below Cloud Run's 480s timeout |

Chat/session/document routes require `Authorization: Bearer <Firebase ID token>`. `GET /health` and `GET /models` are public. Chat picker is **Gemini-only**.

Firestore layout:
- Sessions: `users/{uid}/sessions/{session_id}/messages/{message_id}`
- Jobs: `users/{uid}/jobs/{job_id}`
- Documents: `users/{uid}/documents/{document_id}`
- RAG chunks: `users/{uid}/rag_chunks/{chunk_id}`
- RAG settings: `users/{uid}/settings/rag`
- Sent job outbox: `job_outbox/{uid}__{job_id}` (`expires_at` TTL after seven days)

Sessions persist an explicit `rag_document_ids` scope. Missing legacy scope is
an empty list, never an implicit search of every ready document. Supported
standalone images are JPEG, PNG, WebP, and AVIF; HEIC/HEIF are rejected because
the runtime does not include those codecs.

## Entrypoints

| Process | Module | Port (local) |
|---------|--------|--------------|
| API | `app.main:app` | 8000 |
| Title worker | `app.worker.main:app` | 8081 (`make dev-worker`) |
| Ingest worker | `app.worker.ingest:app` | 8082 (`make dev-ingest`) |

Same Docker image; Cloud Run workers override CMD to the worker modules.

## Local

```bash
# from repo root — fill root .env first
make env
# gcloud auth application-default login   # Firestore + token verify
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000
# optional:
uv run uvicorn app.worker.main:app --reload --port 8081
uv run uvicorn app.worker.ingest:app --reload --port 8082
```

Or `make dev` / `make dev-worker` / `make dev-ingest` from root.

Title/ingest jobs stay disabled locally unless `JOBS_ENABLED` / `DOCUMENTS_ENABLED` are true (and usually real Pub/Sub topics).
