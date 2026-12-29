# AGENTS.md

Living guide for humans and coding agents working on this repo.  
**Keep this file updated** when you learn something new, change a stack choice, or finish a phase (see [Keeping this file current](#keeping-this-file-current)).

---

## Project vision

Build a **production-shaped RAG chatbot** in phases, learning real cloud services (not a hand-managed VM). Start simple (Q/A + follow-ups), then add auth, SSE/streaming, Pub/Sub workers, embeddings/vector DB, and eventually the **same app on Azure and AWS**.

| Phase | Focus | Status |
|-------|--------|--------|
| 1 | Split FE/BE Q/A + history (GCP) | Done |
| 2 | Auth + SSE streaming | Done |
| 3 | Pub/Sub + workers / jobs | Done |
| 4 | RAG: docs, embeddings, vector DB | Done |
| 5 | Azure + AWS ports | Current |

Design for portability **now** (adapters, LiteLLM model strings, Terraform per cloud) even while implementing GCP first.

---

## Preferred tools

### Frontend

- TypeScript, React, Vite
- Tailwind CSS, shadcn/ui
- TanStack Query (server/API state)
- Zustand (client UI / session state)
- Package manager: **pnpm 12.4.1 only**, from `frontend/` (`pnpm install` / `add` / `dev` / `build`); no root Node package

### Backend

- FastAPI, Pydantic v2, pydantic-settings
- Package manager: **uv only** (`uv add` / `uv sync` / `uv run`)
- ASGI server: **uvicorn** (Cloud Run Phase 1; not gunicorn alone)
- Chat LLM: **LiteLLM** — chat picker is **Gemini-only** (`vertex_ai/gemini-…` + ADC) so RAG can pass figure images. `LITELLM_MODEL` is the title-job / omitted-request fallback. `LITELLM_API_KEY` remains for local `gemini/*` if you skip Vertex.
- Chat history: **Firestore only** — `users/{uid}/sessions/{session_id}/messages`; session docs persist explicit `rag_document_ids` and missing legacy scope means no documents
- Auth: **Firebase Auth** (email/password, Google, GitHub) + `firebase-admin` ID-token verify in a worker thread; durable `AuthSessionStore` sessions under `users/{uid}/auth_sessions`. Protected API requests require Bearer + `X-App-Session`; expire at 1 hour idle or 24 hours after verified authentication. Only trusted visible app interactions renew idle expiry. TTL is cleanup only (absolute deadline + 24 hours).
- Chat transport: sync `POST /chat` + SSE `POST /chat/stream`
- Async jobs: **Pub/Sub** + private Cloud Run workers (same image): title (`app.worker.main:app`) and ingest (`app.worker.ingest:app`)
- Queue portability: `QueueClient` / `JobStore` protocols under `providers/queue` and `providers/job_store` (GCP Pub/Sub + Firestore now)
- RAG: `BlobStore` / `DocumentStore` / `DocumentParser` / `EmbeddingClient` / `VectorStore` / `Reranker` under `providers/` — GCS + Document AI Layout Parser + Gemini Embedding 2 + Firestore vectors (Vertex Vector Search code-ready, undeployed by default). JPEG/PNG/WebP/AVIF are decoder-validated; HEIC/HEIF are unsupported. Library progress is API SSE (`GET /documents/events`); ingest still uses Pub/Sub → the private ingest worker.
- SQLAlchemy + Alembic: **only when a SQL database is intentionally introduced** — not for Firestore
- Logging: stdlib via `app/utils/logger.py`; `LOG_LEVEL` from root `.env`
- Tracing: optional OpenTelemetry GCP Trace exporter (`uv sync --extra tracing`, `OTEL_EXPORTER=gcp`); no-op by default

### Cloud (Phase 1–4 — GCP)

- Backend: Cloud Run (Docker) — API (`gcp-chatbot-api`) + private title worker (`gcp-chatbot-worker`) + private ingest worker (`gcp-chatbot-ingest`)
- Frontend: Firebase Hosting (static `frontend/dist`)
- LLM: LiteLLM → Gemini catalog (`vertex_ai/gemini-…`) via ADC / Cloud Run SA; embeddings `vertex_ai/gemini-embedding-2` (768-d, global)
- History: Firestore Native (`users/{uid}/sessions/…`; jobs at `users/{uid}/jobs/{job_id}`; RAG at `users/{uid}/documents/` + `rag_chunks/`)
- Jobs: Pub/Sub `chat-jobs` → title worker `/internal/pubsub/title`; `document-jobs` → ingest `/internal/pubsub/document` (+ DLQs)
- Documents: private GCS `{project}-chatbot-docs`; Document AI Layout Parser (`us`) for PDF/HTML
- Vector: Firestore vector search is the live default; Vertex Vector Search Terraform is `count=0` until `enable_vertex_vector_search=true`
- Secrets: Secret Manager
- Images: Artifact Registry — default `make deploy-backend` is local `docker buildx --push`; `BUILD=gcp` uses Cloud Build
- IaC: Terraform under `infra/terraform/gcp/` (one module per service)

### Multi-cloud mindset

- Routes/services must not import `google.cloud` directly — use `providers/`
- Frontend only knows `VITE_API_BASE_URL` (set in `frontend/.env`)
- LLM: chat `model` is chosen from the Gemini allowlist (`GET /models`); `LITELLM_MODEL` stays the title-job default (e.g. `azure/...`, `bedrock/...` later)
- Store: `ChatStore` protocol → Firestore now; Cosmos / DynamoDB later
- Queue: `QueueClient` protocol → Pub/Sub now; Service Bus / SQS later
- Blob / parse / embed / vector: protocols under `providers/` — GCS / Document AI / LiteLLM embeddings / Firestore vectors now
- Mirror Terraform module names under `azure/` and `aws/` later

---

## Repo conventions

```text
backend/     # FastAPI + uv
frontend/    # React + Vite + pnpm
docs/        # Few living docs (see below) — not docs/phase-N/
infra/       # Terraform per cloud / per service
scripts/     # Deploy helpers
frontend/firebase.json, frontend/.firebaserc.example  # Hosting config with the SPA
```

- Root `.env` is loaded by Make, deploy scripts, **and local FastAPI**. On `make deploy-backend` / `make tf-apply`, app knobs (`LITELLM_MODEL`, …) are passed as Terraform `additional_env_vars`; Terraform rejects infrastructure-owned keys in that map. Job flags, topics, leases, bucket, and Vertex IDs always come from Terraform. CORS allows localhost + `https://{GCP_PROJECT_ID}.web.app` automatically (optional `CORS_ALLOWED_ORIGINS` for custom domains). Terraform state intentionally remains local and is project-validated/backed up before mutation. `frontend/.env` is Vite-only.
- `frontend/.firebaserc` holds the Firebase project id — gitignored; copy from `.firebaserc.example` (`make env`)
- Phase 1: non-secret config in `.env`. Do not store secrets in Terraform state; move secrets to Secret Manager later
- Pydantic models: single file `backend/app/schema.py` until it becomes unmanageable
- One root `.gitignore` only
- No secrets in git; use `.env.example` placeholders
- Keep root/frontend `.env` files aligned with their respective examples' variable order and comments while preserving configured values; leave optional local workers disabled unless explicitly enabled.
- Public Cloud Run invoker is OK for the SPA API; **app-level** Firebase Auth locks chat/session routes (Phase 2)
- Worker Cloud Run is **private** (Pub/Sub OIDC invoker only) — never grant `allUsers` run.invoker on the title or ingest worker
- DI: Phase 1 used `app.state`; prefer FastAPI `Depends` as the app grows (auth already uses `Depends`)
- Avoid: treating Firebase Auth as needing a private key in Secret Manager — verify ID tokens with Admin SDK + ADC
- Avoid: nesting both `session_id` and `conversation_id` — keep `session_id` under `users/{uid}/sessions/`
- Avoid: importing `google.cloud` outside `providers/` (queue/store stay behind protocols)
- Avoid: regenerating session titles on every turn — one deterministic `title:{session_id}` job; skip `running`/`succeeded`; republish stranded `queued`; `requeue_job` then republish `failed`
- Avoid: ACK-ing Pub/Sub `skipped` (lease held) with 2xx — return 503 so the message stays outstanding
- Avoid: returning 500 for permanent title failures (session gone) — ACK `failed_permanent` so they do not burn the DLQ budget
- Avoid: omitting Cloud Scheduler OIDC audience when the reconcile URL has a path — Cloud Run IAM expects the ingest service URI.
- Avoid: blocking `PublisherClient.publish().result()` on the asyncio event loop — use `asyncio.to_thread`
- Avoid: offering non-Gemini chat models in the picker — RAG figure citations need multimodal Gemini. Title jobs keep using `LITELLM_MODEL`.
- Avoid: tagging Cloud Run images only as `:{gitsha}` — retagging the same SHA does not roll a revision. `make deploy-backend` pins the Artifact Registry digest.
- Avoid: pushing default Mac/OrbStack images to Cloud Run (arm64 / OCI index). Local deploy uses `docker buildx --platform linux/amd64 --provenance=false --sbom=false`. Opt into Cloud Build with `make deploy-backend BUILD=gcp` when you want linux/amd64 built in GCP.
- Avoid: Cloud Run `command` overrides like `["uvicorn"]` — Cloud Run resolves that binary against a default PATH (not `/app/.venv/bin`). Use `/app/.venv/bin/uvicorn`. Do not override CMD on the `make tf-bootstrap` hello placeholder (it has no uvicorn).
- Avoid: defaulting Terraform `cloud_run_image` to the hello placeholder — a later `make tf-apply` would replace a live digest. First create is `make tf-bootstrap`; steady-state apply reads the live image.
- Avoid: forwarding `JOBS_ENABLED` / `PUBSUB_TOPIC` / `JOB_LEASE_SECONDS` / `DOCUMENTS_ENABLED` / document Pub/Sub / Vertex index env from root `.env` onto Cloud Run — local flags must not disable production jobs or secretly enable Vertex serving.
- Avoid: persisting chat transcripts / session lists in `localStorage` — Zustand persist is UI prefs only (`selectedModel`, `sidebarOpen`).
- Avoid: sending `str(exc)` to SSE/worker HTTP clients — log internals; return a stable client-safe detail.
- Avoid: treating any `gcloud run services describe` failure as “service missing” — only NOT_FOUND may fall back; auth/network errors must fail closed (never apply hello over a live service).
- Avoid: expanding an empty Bash array with `"${arr[@]}"` under `set -u` on macOS Bash 3.2 — skip the expansion when the array is empty.
- Avoid: setting Pub/Sub ack deadline, worker timeout, and job lease to the same 120s with only 5 delivery attempts — stagger timeout < ack < lease and keep a higher DLQ budget.
- Avoid: leaving in-flight SSE callbacks live across session switch / logout / account change — bump a stream generation and abort; ignore stale `onToken`/`onDone`.
- Avoid: dropping the leftover SSE buffer after `reader.read()` returns `done` — flush `decoder.decode()` and parse the trailing event.
- Avoid: shipping LiteLLM Vertex partner/open MaaS models (Gemma/GPT-OSS/Llama/DeepSeek/Qwen) without `google-cloud-aiplatform` — Gemini REST can work; those routes import `vertexai`.
- Avoid: cataloguing Claude, Grok, or Mistral in the picker until Model Garden **Enable** plus a successful predict (non-zero quota) are confirmed on this project. Console Enable cannot be completed by Terraform when partner terms/questionnaires are required.
- Avoid: deploying Vertex Vector Search by default — a deployed index bills ~$70/month with no scale-to-zero. Keep `enable_vertex_vector_search=false` until an explicit smoke test; then set it false again to undeploy.
- Avoid: auto-deploying / undeploying Vertex Vector Search from the UI picker — index deploy takes 10–30+ minutes.
- Avoid: sending whole PDFs to Gemini Embedding 2 (6-page cap) — parse first, embed text chunks and figure crops.
- Avoid: batching independent chunks/figures as Gemini Embedding 2 input parts — it returns one combined vector. Send one chunk/figure per request with bounded concurrency; verify multi-chunk and image cardinality against the real provider before release.
- Avoid: sending a whole PDF over 15 pages or 20 MB to Document AI **online** `process` — slice locally (whichever bound hits first), then merge chunks. This is not the async Document AI BatchProcess API.
- Avoid: rejecting a whole PDF for `too_many_pages` — truncate to `max_pdf_total_pages` (timeout budget) and stop at `max_chunks_per_doc`.
- Avoid: ACK-ing ingest `skipped` with 2xx — same 503 lease rule as title jobs.
- Avoid: persisting RAG settings in `localStorage` — user RAG prefs live in Firestore `users/{uid}/settings/rag`.
- Avoid: putting a custom domain only on Cloud Run CORS — signed document PUT/GET goes to GCS; the documents bucket needs the same origin (`CORS_ALLOWED_ORIGINS` → Terraform `cors_allowed_origins`).
- Avoid: managing Firestore vector indexes with `google_firestore_index` — Create 409s on retry while Get/List 404, so Terraform never records state. `scripts/ensure_firestore_vector_indexes.sh` (run by `make tf-apply` / `make deploy-backend`) is the idempotent create.
- Avoid: creating `rag_chunks` vector indexes as COLLECTION_GROUP — `find_nearest` on `users/{uid}/rag_chunks` is COLLECTION scope; the wrong scope 400s every RAG chat.
- Avoid: passing nested vector-config shorthand with unescaped commas to gcloud; use JSON with an alternative dictionary separator, and verify Firebase CLI architecture before deployment.
- Avoid: exposing Pub/Sub to the browser — document ingest events are authenticated API SSE (`GET /documents/events`); Pub/Sub stays worker-only.
- Avoid: keeping `GET /documents/events` (or an 8s poll) open while signed in with nothing in flight — Cloud Run cannot scale to zero with a live request. Watch only when the library modal is open or a doc is in-progress/deleting.
- Avoid: embedding the chat query when Knowledge is off or no in-scope document is `ready`.
- Knowledge settings are library-wide per user: fixed, recursive, paragraph/section-aware, sentence-aware, or semantic; defaults recursive / 512 approximate tokens / 50 overlap. Both numeric controls are editable (64–4096 size, 0 ≤ overlap < size). New uploads cache full parsed blocks and figures under checksum-keyed `parsed/v1/`; rebuilds reuse that artifact, with an indexed cap of 1000. Legacy PDFs are excluded from automatic rebuild; the owner will delete them.
- Avoid: rebuilding from existing vectors or silently reparsing a missing/corrupt marked parse cache. Keep cached artifacts independent of vector generations; delete/audit them with their owning document. Semantic splitting adds adjacent-group embedding calls, still under the single-attempt policy.
- Library chunking changes transactionally increment `chunking_revision` and set `rebuild_pending`; Scheduler discovers the COLLECTION_GROUP settings flag and recovers fanout. Keep old active generations readable until replacement succeeds; never automatically restart Failed documents.
- Avoid: treating Firestore `in` as unbounded — fan out batches of 30 and merge.
- Avoid: deleting the live vector generation before the new one is ready.
- Avoid: inheriting Cloud Run's default concurrency of 80 on the 2 GiB ingest worker.
- Avoid: granting project-wide `secretmanager.secretAccessor` when a per-secret binding exists.
- Avoid: falling back to in-memory adapters on Cloud Run when a GCP setting is missing.
- Avoid: publishing a document job before its queued/tombstoned operation state and pending outbox are durable.
- Avoid: completing a running job without its current fence token or writing vectors after operation ownership is lost; aborted workers must not delete an active generation or pending vectors owned by a replacement lease.
- Avoid: deleting document metadata without atomically releasing its reserved count and byte quota.
- Avoid: renumbering filtered citations in the UI — persist and render `source_number`.
- Avoid: accepting HEIC/HEIF without a decoder in the production image.
- Avoid: silently enabling all ready documents when a session has no persisted RAG scope.
- Avoid: enabling monitoring without `monitoring_notification_email`; explicitly disable monitoring instead.
- Avoid: assuming saved gcloud config means the CLI is installed — verify version, account, and project before deploy.
- Avoid: saving raw Google REST error responses as release identifiers; use HTTP failure checks and the verified quota project for operator requests when required.
- Avoid: resolving stable project numbers inside modules that depend on a changing Cloud Run image — deferred data reads force unnecessary IAM replacement. Pass the root-resolved project number into Pub/Sub/Scheduler and verify image-only plans contain only the three Cloud Run updates.
- Avoid: granting Cloud Build only Artifact Registry writer — its runtime also needs read access to the chosen source staging bucket.
- Avoid: enabling Firebase ID-token revocation checks without `roles/firebaseauth.viewer` on the API runtime service account; `verify_id_token(check_revoked=True)` reads the user record.
- Avoid: passing `ignore_not_found` to Cloud Storage `Blob.delete()`; catch `google.api_core.exceptions.NotFound` around generation-guarded deletes for idempotent cleanup.
- Avoid: assuming Terraform state proves the Cloud Build source bucket exists; check the bucket before a GCP build and restore it with Terraform if it was removed.
- Avoid: relying on Firebase token refresh, polling, SSE messages, focus, or automatic scrolling as user activity; verify a durable app session on requests and recheck SSE at least every minute and at its deadline.
- Avoid: publishing auth state during captured input dispatch; defer trusted activity to a coalesced, generation-checked next task so React accepts controlled-input edits first (a microtask can run between native listeners). Preserve unsaved chunking drafts across settings refreshes.
- Avoid: adding a document to upload cleanup ownership before `already_indexed` is resolved; existing indexed documents must survive duplicate lookup failures/cancellation.
- Avoid: automatically retrying document processing after failure — ingest/reindex get one attempt per operation. Persist failure/cleanup, retain the source, and offer manual Retry for transient/unknown errors. Retry gets one fresh attempt; failed reindex requires an explicit backend. Delivery recovery may finalize interrupted attempts but must not repeat processing. Disable embedding and Document AI SDK processing retries.
- Avoid: selecting nearest vectors before filtering by active generation; pass document-to-generation mappings and use a COLLECTION index on document_id + generation + embedding.
- Avoid: allowing Retry or reindex while cleanup is pending, reusing failed generation numbers, or turning successful reindex retirement failures into Failed. Terminal reindex failure removes both old and pending generations and retains its source.
- Avoid: publishing a deletion operation after a failed metadata compare-and-update; retry three reads/updates, then return 409.
- Avoid: removing new document error codes from the safe-code allowlist; Retry/conflict routes must preserve their intended 400/409 responses.
- Rollout gate: user deletes old library documents; verify no document metadata or pending document work before orphan cleanup/deployment. Audit with `app.providers.maintenance.gcp_audit`; verify real Firestore generation queries and auth-session TTL with `app.providers.maintenance.verify_firestore`. Keep Vertex serving disabled.
- Production session/recovery rollout completed 2026-10-02 using local Docker and pinned image digests. Existing users must sign in again once; see `docs/deploy.md` for release identifiers and live verification scope.
- Library chunking/cache rollout completed 2026-10-03 using local Docker. The rebuild index is READY; live PDFs verified all five strategies, future-upload preferences, one parse per document, one attempt per operation, and active-generation retirement/retrieval. Hosted typing/reload/mobile checks include the real session activity listener.

### Out of Phase 4 (do not build yet)

Conversation summarization / context compaction, URL/Drive ingest, Document AI **BatchProcess** (async GCS jobs), DOCX/PPTX/XLSX, org-shared knowledge bases, cross-backend retrieval merge, SQLAlchemy/Cloud SQL, IAP/IAM edge gate, serving FE from the API container.

---

## Documentation (keep it small)

Only these files under `docs/`:

| File | Role |
|------|------|
| [docs/README.md](docs/README.md) | Index |
| [docs/architecture.md](docs/architecture.md) | System, ADRs, multi-cloud |
| [docs/development.md](docs/development.md) | Local, `.env`, CORS, logging |
| [docs/deploy.md](docs/deploy.md) | GCP deploy: Terraform APIs/infra, Cloud Run, Firebase CLI Hosting |
| [docs/lessons.md](docs/lessons.md) | **Battle-tested** gotchas / deploy diary |

**Do not** create one Markdown file per tiny topic. Prefer adding a section to an existing file. Add a new doc only when a topic truly does not fit.

### Battle-tested docs (mandatory)

Whenever you hit a real failure (deploy, IAM, CORS, billing, LiteLLM, Firestore, Make/env confusion, etc.):

1. **Fix the issue** in code/scripts if needed.
2. **Append an entry to [docs/lessons.md](docs/lessons.md)** in the same change (dated: symptom / cause / fix / avoid next time).
3. If the lesson is a standing rule for agents, also add a one-line **Avoid:** under [Keeping this file current](#keeping-this-file-current) or conventions above.

“Battle-tested” means written from **pain that already happened**, not theorizing. Empty `lessons.md` diary sections are a smell — fill them as you ship.

---

## Local commands (cheat sheet)

```bash
make env               # create .env files from examples
# edit root .env → GCP_PROJECT_ID, LITELLM_MODEL (+ LITELLM_API_KEY only if not Vertex)
# local Firestore: gcloud auth application-default login
make help
make install
make dev
make test
make tf-bootstrap      # first create: hello Cloud Run placeholder (refuses if a real image is live)
make tf-apply          # APIs + SAs, Firestore, secrets, Pub/Sub; keeps the live Cloud Run digest; ensures rag_chunks vector indexes
make push-secrets      # only for API-key models; skip for vertex_ai/*
make deploy-backend              # local docker buildx --push + terraform apply (API + title + ingest workers)
make deploy-backend BUILD=gcp    # Cloud Build in GCP (uploads backend/ only) + terraform apply
make show-outputs
make deploy-frontend   # Firebase CLI only (auto ensure-firebase; firebase login once)
make dev-worker        # optional local title worker on :8081
make dev-ingest        # optional local ingest worker on :8082
make eval              # RAG golden set (recall@k)
make dlq-list          # sample Pub/Sub DLQ messages
make vertex-smoke      # print Vertex deploy/undeploy loop

# Teardown
make tf-destroy CONFIRM="$GCP_PROJECT_ID" # remove TF infra + disable Hosting (keep project)
make delete-project CONFIRM=yes    # delete GCP project + clear local TF state / stale .firebaserc
```

Cost labels: Terraform tags Cloud Run / AR / secrets / Pub/Sub with `env`, `app=chatbot`, `service=…`. Vertex token labels need `LITELLM_MODEL=vertex_ai/…` (request `labels` via LiteLLM). See [docs/deploy.md](docs/deploy.md).

Firebase: do **not** rely on Console — `make ensure-firebase` / `deploy-frontend` runs `firebase projects:addfirebase` and writes `.firebaserc`.

Raw commands:

```bash
cd backend && uv sync && uv run uvicorn app.main:app --reload --port 8000
cd backend && uv run uvicorn app.worker.main:app --reload --port 8081
cd backend && uv run uvicorn app.worker.ingest:app --reload --port 8082
cd frontend && pnpm install && pnpm dev
```

Local without GCP: not supported for Vertex — use ADC. For `gemini/*`, set `LITELLM_API_KEY` in root `.env`. Title/ingest jobs stay disabled locally unless `JOBS_ENABLED` / `DOCUMENTS_ENABLED` plus the matching Pub/Sub topics are set. Those local flags do **not** change Cloud Run.

---

## Keeping this file current

Whenever you (or an agent) **learn something new** or change how the project works, update this file in the same change when possible:

1. **New tool / library / cloud service** — add it under Preferred tools (and note what it replaces).
2. **New phase started or finished** — update the Phase table status.
3. **Decision that agents must follow** — short bullet here; longer ADR section in `docs/architecture.md`.
4. **Workflow change** — update the cheat sheet / package-manager rules.
5. **Mistake we do not want to repeat** — one-line “Avoid: …” here **and** a full entry in `docs/lessons.md`.

Do **not** treat `AGENTS.md` as write-once. Prefer small, frequent updates over letting it drift from the repo.
