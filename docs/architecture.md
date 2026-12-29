# Architecture

Split-stack RAG chatbot: two independently deployed apps on GCP. Phases 1–4 (Q/A, SSE, Firebase Auth, title jobs, document ingest, multimodal RAG) are done. Phase 5 is the Azure and AWS port.

## Components

- **Frontend:** React + Vite SPA on Firebase Hosting
- **Backend API:** FastAPI (uvicorn) on Cloud Run (`gcp-chatbot-api`)
- **Title worker:** FastAPI push handler on private Cloud Run (`gcp-chatbot-worker`, same image)
- **Ingest worker:** FastAPI push handler on private Cloud Run (`gcp-chatbot-ingest`, same image)
- **Reconciler:** Cloud Scheduler OIDC → ingest `POST /internal/reconcile`
- **LLM:** LiteLLM → Gemini catalog (`GET /models`); `LITELLM_MODEL` for title jobs
- **Embeddings:** LiteLLM `vertex_ai/gemini-embedding-2` (768-d, text + images)
- Each chunk and figure gets its own embedding request: Gemini Embedding 2 combines multiple input parts into one vector. Requests run concurrently up to `EMBEDDING_CONCURRENCY`, preserve input order, and cancel unfinished sibling requests on failure or cancellation. Count, dimensions and finite-value checks remain strict.
- **History:** Firestore Native (`ChatStore`) — `users/{uid}/sessions/{session_id}/messages`
- **Documents:** private GCS + Firestore metadata; Layout Parser for PDF/HTML
- **Vectors:** Firestore vector search (live default); Vertex Vector Search code-ready, undeployed by default
- **Jobs:** Firestore `users/{uid}/jobs/{job_id}` + Pub/Sub `chat-jobs` / `document-jobs`
- **Auth:** Firebase Auth (email/password, Google, GitHub); API verifies ID tokens
- **Secrets / images:** Secret Manager, Artifact Registry

```mermaid
flowchart TB
  UI[React_Vite_SPA]
  FH[Firebase_Hosting]
  FA[Firebase_Auth]
  CR[Cloud_Run_API]
  WRK[Cloud_Run_Worker]
  ING[Cloud_Run_Ingest]
  SCH[Cloud_Scheduler]
  PS[(PubSub_chat_jobs)]
  DPS[(PubSub_document_jobs)]
  DLQ[(PubSub_title_DLQ)]
  DDLQ[(PubSub_document_DLQ)]
  GCS[(PrivateGCS)]
  FS[(Firestore)]
  DA[DocumentAI]
  VA[LiteLLM_Gemini]
  AR[Artifact_Registry]

  UI --> FH
  UI --> FA
  UI -->|"POST_/chat/stream + Bearer"| CR
  UI -->|signed_PUT| GCS
  CR --> FS
  CR --> VA
  CR -->|publish_title_job| PS
  CR -->|publish_document_job| DPS
  PS -->|OIDC_push| WRK
  DPS -->|OIDC_push| ING
  SCH -->|OIDC_POST_/internal/reconcile| ING
  PS -.->|retries_exhausted| DLQ
  DPS -.->|retries_exhausted| DDLQ
  WRK --> FS
  WRK --> VA
  ING --> GCS
  ING --> DA
  ING --> FS
  ING --> VA
  AR -->|same_image| CR
  AR -->|same_image| WRK
  AR -->|same_image| ING
```

## Request flow

1. User signs in (Firebase Auth) and sends a message in the SPA.
2. Frontend `POST`s `{ session_id?, message, model?, rag? }` to Cloud Run `/chat/stream` with `Authorization: Bearer <idToken>` and `X-App-Session: <opaqueToken>` (SSE). Sync `POST /chat` remains for tests/non-stream clients. `model` must be on the Gemini allowlist from `GET /models`. `rag` is optional; omitted requests use Firestore `users/{uid}/settings/rag`.
3. Backend verifies the ID token, loads last N messages from Firestore under that user.
4. The **user turn is persisted before generation** so a cancelled SSE still leaves the question in history.
5. Backend streams LiteLLM tokens as SSE `token` events; emits `session` / `done` / `error`.
6. On success, backend appends the assistant message. A truncated first-user-message title is written as an immediate fallback.
7. After a successful assistant turn, the API reconciles one deterministic title job (`title:{session_id}`) when `JOBS_ENABLED=true`. `running` / `succeeded` jobs are skipped; a stranded `queued` job is republished; a `failed` job is moved back to `queued` then republished.
8. Pub/Sub pushes to the private worker; the worker generates a short LLM title, persists it on the session doc, and marks the job succeeded. Follow-ups and page refreshes read the stored title — they do not regenerate it.

API: `GET /health`, `GET /models`, `POST /chat`, `POST /chat/stream`, `GET /sessions`, `GET /sessions/{id}`, `DELETE /sessions/{id}`, `GET /rag/backends`, `GET|PUT /rag/settings`, `POST /documents/uploads`, `POST /documents/{id}/complete`, `GET /documents`, `GET /documents/events`, `GET|DELETE /documents/{id}`, `GET /documents/{id}/file`, `POST /documents/{id}/reindex`, `POST /documents/reconcile`, `GET /jobs/{id}`.

The knowledge library watches ingest over **API SSE** (`GET /documents/events`, authenticated `fetch` — not `EventSource`). Pub/Sub stays worker-only (browser clients never subscribe). Workers write `stage` / `progress` to Firestore; the API polls that collection and emits `snapshot` / `document` / `deleted` events. `GET /documents/{id}/file` returns a short-lived signed GET for view/download.

Worker: `GET /health`, `POST /internal/pubsub/title` (Pub/Sub only).
Ingest: `GET /health`, `POST /internal/pubsub/document` (Pub/Sub only), `POST /internal/reconcile` (Cloud Scheduler OIDC).

## Portability seams

| Concern | Interface | GCP now |
|---------|-----------|---------|
| LLM | `LLMClient` | `LiteLLMClient` (`vertex_ai/gemini-…` catalog + ADC; optional `gemini/…` API key for titles) |
| Embeddings | `EmbeddingClient` | LiteLLM Gemini Embedding 2 |
| Chat history | `ChatStore` | `FirestoreChatStore` |
| Documents | `DocumentStore` / `BlobStore` / `DocumentParser` | Firestore / GCS / Layout Parser |
| Vectors | `VectorStore` | Firestore (live); Vertex adapter when env is set |
| Rerank | `Reranker` | Identity (live); Vertex Ranking stub |
| Queue | `QueueClient` | `PubSubQueueClient` (or `MemoryQueueClient` locally) |
| Job status | `JobStore` | `FirestoreJobStore` |
| Frontend API host | `VITE_API_BASE_URL` | Cloud Run API URL |

Route handlers never import `google.cloud` — only `providers/` do.

## Multi-cloud map

| Capability | GCP (now) | Azure (later) | AWS (later) |
|------------|-----------|---------------|-------------|
| Backend containers | Cloud Run | Container Apps | App Runner / ECS Fargate |
| Frontend static | Firebase Hosting | Static Web Apps / Blob+CDN | Amplify / S3+CloudFront |
| LLM | LiteLLM → Vertex Gemini (`vertex_ai/…` + ADC) | LiteLLM → Azure OpenAI | LiteLLM → Bedrock |
| Chat history | Firestore | Cosmos DB | DynamoDB |
| Async jobs | Pub/Sub + Cloud Run worker | Service Bus + worker | SQS + worker |
| Secrets | Secret Manager | Key Vault | Secrets Manager |
| Images | Artifact Registry | ACR | ECR |
| Auth | Identity Platform / Firebase Auth | Entra ID / Easy Auth | Cognito |

Switch LLM clouds mainly via `LITELLM_MODEL` + credentials. Mirror Terraform under `infra/terraform/azure/` and `…/aws/` later.

## Decisions (ADRs)

### ADR-001: Split frontend and backend deploys

React on Firebase Hosting; FastAPI on Cloud Run — separate pipelines, CORS, multi-cloud analogs.

### ADR-002: Cloud Run over GKE / VMs

Scale-to-zero, Docker-portable, low learning cost.

### ADR-003: Firestore for chat history

Native mode only in Phase 1. SQLAlchemy/Alembic deferred until SQL is intentional.

### ADR-004: LiteLLM for chat

`LLMClient` + `LiteLLMClient`. Chat requests pick from a Vertex-only allowlist (`GET /models`); each catalog entry has its own `vertex_location`. Default / title jobs: `LITELLM_MODEL` (`vertex_ai/…` + ADC, or `gemini/…` + `LITELLM_API_KEY`). No mock LLM in the app.

### ADR-005: uv + pnpm only

Lockfile-first; no pip/npm as source of truth.

### ADR-006: uvicorn on Cloud Run

ASGI for FastAPI; Cloud Run scales instances — no gunicorn for Phase 1.

### ADR-007: Few living docs

Consolidate under `docs/` (`architecture`, `development`, `deploy`, `lessons`). Update in place; avoid `docs/phase-N/` folders and one-file-per-tiny-topic sprawl.

### ADR-008: SSE for chat UI

Primary chat UX uses `POST /chat/stream` (`text/event-stream`) with events `session` / `token` / `done` / `error`. Sync `POST /chat` remains for tests and non-stream clients. Frontend uses `fetch` + `ReadableStream` (not `EventSource`) so `Authorization` headers work with Firebase Auth.

### ADR-009: Firebase Auth + path ownership

AuthN: Firebase Auth (email/password, Google, GitHub). FastAPI verifies ID tokens and checks revocation with `firebase-admin` (Google public certs + ADC; no private key / no Secret Manager for Auth). The API runtime service account needs `roles/firebaseauth.viewer` because revocation checks read the user record. AuthZ: Firestore layout `users/{uid}/sessions/{session_id}/messages/{message_id}` — ownership is the path. Cloud Run stays publicly invokable; the API rejects missing, invalid, expired, disabled-user, and revoked tokens. Phase 1 flat `sessions/*` is not migrated.

### ADR-010: Pub/Sub push worker for session titles

Phase 3 keeps interactive chat on the API (sync + SSE). Background work uses Pub/Sub with an authenticated **push** subscription to a **private** Cloud Run worker (OIDC SA invoker — no `allUsers`). First job type is one-shot session title generation (`title:{session_id}`). Later successful turns skip `running` / `succeeded`; they republish a stranded `queued` job and `requeue_job` a `failed` record before republish. Titles are not regenerated once `succeeded`. Titles are persisted on the session document (`title_source=fallback` then `llm`). Job status lives at `users/{uid}/jobs/{job_id}` with leases for at-least-once delivery.

Worker HTTP mapping for Pub/Sub: `succeeded` / `duplicate` / `failed_permanent` → 200 (ACK); `skipped` (lease held) → 503 (retry); transient processing errors → 500; malformed payload → 400 (retry then DLQ). Permanent failures (session gone, unsupported type/schema) ACK after marking `failed` so they do not burn the DLQ budget. OIDC `audience` is the worker Cloud Run service URI (not the `/internal/pubsub/title` path). Timing is staggered: worker timeout **90s** < ack deadline **120s** < job lease **180s**; `max_delivery_attempts` is **20**. Running jobs require their current fence token for completion. The outbox is written before publication; a post-publish bookkeeping failure leaves it pending for safe duplicate delivery. Sent outbox rows expire through Firestore TTL after seven days. Conversation summarization is deferred.

### ADR-011: Gemini-only chat model picker

The composer exposes a global, browser-persisted model preference. The API allowlists **Gemini** Vertex IDs only (`vertex_ai/gemini-…`) so RAG can pass figure images as multimodal parts. Unknown models are HTTP 400. Title generation does not follow the picker — it uses `LITELLM_MODEL`. Text-only partner MaaS models (GPT-OSS, Llama, DeepSeek, Qwen, Gemma) are omitted from the picker because they cannot consume retrieved figures.

### ADR-012: Dual vector backends, Firestore live, Vertex opt-in

Knowledge settings use one strategy per user/library: fixed-size windows, recursive splitting (paragraph → line → sentence → word), paragraph/section-aware splitting, sentence-aware splitting, or semantic splitting. Defaults are Recursive, 512 approximate tokens per chunk, and 50 overlap. Both numeric fields are editable; a token is estimated as four characters, size is 64–4096, and overlap is 0 up to size minus one. Semantic splitting compares adjacent bounded sentence groups, selects the largest topic changes (top 10% of nonzero cosine distances), and then enforces size/overlap. It adds embedding calls before final chunk embeddings. Long paragraphs/sentences fall back to bounded windows.

New uploads persist private, source-checksummed artifacts at `{uid}/{document_id}/parsed/v1/{checksum}/manifest.json`, with full text/layout blocks, page/heading metadata, and separate figure objects/MIME types. [Document AI layout blocks](https://docs.cloud.google.com/document-ai/docs/reference/rest/v1/Document#DocumentLayout) provide text hierarchy, tables and lists independently of provider chunk sizes. Rebuilds read this artifact instead of calling Document AI again; missing/corrupt marked artifacts fail explicitly. Existing PDFs are not migrated or automatically rebuilt: the owner will delete them. Cached artifacts belong to their document and are removed/audited with its source and figures.

Saving settings transactionally increments `chunking_revision` and sets `rebuild_pending` in `users/{uid}/settings/rag`; enqueueing follows that durable write. Reconciliation discovers pending settings using a collection-group field index and resumes interrupted fanout. Ready cached documents rebuild on their current backend; in-flight documents converge to the newest revision after processing/cleanup. Each worker snapshots current settings, records its indexed revision, and retains the active generation until replacement succeeds. Failed documents wait for manual Retry; that Retry uses current library settings and the cached parse. Settings apply to future files too, with no file-specific strategy and the single-attempt policy unchanged. Only indexed chunks/figures are capped at 1000; the reusable parse retains content for future size changes within the parser's page limit.

RAG stores embeddings in a `VectorStore` protocol. **Firestore vector search** is the default and the only live backend until `enable_vertex_vector_search=true`. Vector indexes on `rag_chunks` are **COLLECTION** scope (`users/{uid}/rag_chunks` `find_nearest`), created by `scripts/ensure_firestore_vector_indexes.sh`, not `google_firestore_index`. COLLECTION_GROUP indexes do not satisfy that query. Vertex Vector Search is implemented (STREAM_UPDATE index + public endpoint + one `e2-standard-2` replica) but Terraform `count` is 0 by default because a **deployed** index bills continuously (~$70/month) with no scale-to-zero. `GET /rag/backends` is the source of truth for the UI picker — Vertex appears only when index/endpoint env vars are set. Do not auto-deploy from the picker (index create takes 10–30+ minutes). After a smoke test, set the flag false to undeploy.

Parsing: Document AI Layout Parser for PDF/HTML (OCR + layout chunks + figure crops). PDFs larger than the online process cap are sliced locally into batches of **at most 15 pages or 20 MB** (whichever hits first); each slice has a provider deadline, then chunks/figures are merged with global ordinals and page offsets. PDFs longer than `max_pdf_total_pages` (default **400**, pending production latency measurement) are truncated and expose source/indexed page counts plus the reason. Ingest also stops once `max_chunks_per_doc` is reached. Local split handles UTF-8 Markdown/TXT. Standalone JPEG/PNG/WebP/AVIF files are decoder-validated; HEIC/HEIF are not advertised because the runtime has no codec. Figures are **not** verbalized. Chat retrieval caps figures (default 3) and attaches image bytes to Gemini. Per-chat document selection is an explicit server-persisted session list (`rag.document_ids`, maximum 30); missing legacy scope means no documents. Retrieval isolates backend failures and merges healthy results on cosine similarity in `[0,1]`.

### ADR-015: Fenced document generations and hard deletion

The document row keeps the last successful `vector_backend` / `generation` active while a pending operation owns `pending_vector_backend`, `pending_generation`, and an `operation_id`. Workers heartbeat their lease and may mutate progress, activate vectors, or delete metadata only while that operation token still matches. The active generation stays readable while reindexing is in progress. A failed processing attempt makes the document unavailable, removes both old and pending vectors, and retains the source for eligible manual Retry. Quota reservation plus metadata creation and metadata deletion plus quota release are atomic. Document deletion tombstones first, removes every vector generation, purges every live/archived GCS object generation, then atomically releases quota. GCS paths are immutable create-only objects; bucket versioning is disabled.

### ADR-013: Document events are API SSE, not browser Pub/Sub

Ingest and delete stay Pub/Sub → private Cloud Run ingest worker → Firestore. The SPA cannot subscribe to Pub/Sub. Live library progress uses the same authenticated `fetch` + `ReadableStream` pattern as chat (`GET /documents/events`). Cloud Run’s 300s API timeout drops the stream; the client reconnects. Heartbeat comments keep proxies from idle-out. SSE watchers must not stay open when nothing is in flight.

### ADR-014: Vertex Vector Search public endpoint (opt-in)

The Matching Engine endpoint is `public_endpoint_enabled=true` because this project has no VPC. That is an explicit trade-off for a personal learning app, not a production default. Keep Terraform `count=0` (`enable_vertex_vector_search=false`) until a smoke test; undeploy afterwards. A private endpoint / PSC would be required before exposing this beyond a single GCP project.


### Durable browser authentication sessions

Firebase establishes identity; `AuthSessionStore` enforces device/browser login lifetime independently of Firebase refresh tokens. Firestore stores `users/{uid}/auth_sessions/{sha256(token)}` with verified authentication time, creation/last accepted activity times, idle/absolute deadlines and revocation. Tokens have 256 random bits and are returned only at creation. Never log them. Memory implementations are for tests; production does not fall back to memory.

`POST /auth/session` requires a verified Firebase `auth_time` no older than five minutes. `GET /auth/session` validates without extending expiry; `POST /auth/activity` atomically advances idle expiry only while valid; `DELETE /auth/session` revokes the intended browser session and is idempotent. These four routes allow unverified email identities. Chat/library routes retain email verification and require both Firebase Bearer and `X-App-Session` credentials. Firebase verification retains revocation checks and runs outside the event loop.

A session expires at the earlier of **one hour without app interaction** and **24 hours since authentication**. Activity can extend only idle expiry. Firestore TTL (`purge_after`, absolute expiry + 24 hours) removes old records but never controls authorization. Auth responses are not cached. Expired/revoked app sessions return 401 `session_expired`; missing app credentials require sign-in. Ordinary Firebase token refresh cannot establish a replacement session.

The visible browser records trusted typing, pointer/click, wheel and touch interactions; automatic scrolling, focus, resume, API traffic, job progress and token refresh do not count. Notifications are coalesced with leading/trailing updates; Web Locks coordinate tabs when available. Local idle timers use actual interactions, while server deadlines remain authoritative. Minimal metadata and logout are shared through browser storage; Firebase owns its credentials. An authentication transition hides old content in other tabs while credentials are replaced. Other devices keep independent sessions.

Two minutes before expiry, the UI offers **Stay signed in** for idle expiry or **Sign in again** for daily expiry. Startup/resume validate persisted metadata before exposing authenticated content. Logout immediately hides user content, clears user-scoped state, aborts streams/uploads and signs out Firebase. Generation checks discard old responses, mutations and stream callbacks. SSE revalidates at least every minute and at its current deadline, re-reading renewals; expiry cancels upstream work. Signed source/figure URLs expire no later than the current app-session deadline. Queued backend jobs may finish after logout.

### Document operation recovery and generation isolation

Each ingest/reindex has a unique operation ID, unique job ID and monotonically allocated vector generation. Each operation gets exactly one processing attempt; duplicate delivery and a held lease do not consume attempts. Failures durably mark the document Failed and record cleanup before acknowledgement. Known invalid input requires corrected re-upload; provider outages and unexpected exceptions permit manual Retry after cleanup. Manual Retry creates a fresh operation with one attempt. Embedding document requests and Document AI processing disable automatic request retries. Delivery/reconciliation recovery can finalize a crashed attempt without parsing/embedding again. Timeouts/cancellation persist failure immediately while ownership is retained; crash recovery may wait for the held lease to expire.

Terminal failure atomically records `failure_retryable`, `failed_operation_type`, `cleanup_pending` and exact backend/generation cleanup targets before ACK. A terminal reindex failure removes its old active vectors and partial replacement vectors, excluding the document from retrieval immediately. Its source remains. `POST /documents/{id}/retry` is authenticated/rate-limited, requires transient Failed state, retained source and completed cleanup, and creates a new operation/budget. Failed reindex Retry requires an explicit backend. `/complete` and normal reindex cannot bypass eligibility.

During reindex the old generation remains readable. Queries group selected documents by backend and active generation; Firestore filters generation before nearest-neighbor selection and batches `in` IDs at 30. Vertex datapoints/queries carry generation restrictions too. Hits include generation and are checked against current available metadata after querying and reranking. Figure crops have generation-specific paths. Replacement metadata switches only after all vectors are written. Retirement failures leave Ready status with durable cleanup work; reconciliation scans cleanup-pending records independently of status, with pagination and idempotent exact-generation deletion. New operations are blocked until cleanup is finished.

Chat scope resolves explicit request IDs first, then persisted conversation scope. Omitted new/legacy scope and explicit empty lists select no documents. Knowledge Off and an empty/unavailable selection skip query embedding entirely. Deletion uses three bounded read/compare attempts, persists its tombstone/operation before publication, reuses an existing deletion operation and returns 409 after repeated conflicts. Quota release remains atomic.
