# Development

## Prerequisites

- Python 3.12 (`backend/.python-version`), Node 22, **pnpm 12.4.1**
- **LITELLM_API_KEY** in root `.env` only for API-key models (`gemini/*`, etc.). **Not** for `vertex_ai/*`.
- Local Firestore + Firebase Admin: `gcloud auth application-default login` (no service-account JSON required)
- Firestore database in your GCP project

## What you need (and where)

| Secret / config | Where | Used for |
|-----------------|-------|----------|
| `GCP_PROJECT_ID` / `GCP_REGION` | Root `.env` | Local + deploy scripts + TF `-var`; also drives Hosting CORS |
| `LITELLM_MODEL` / `GCP_LOCATION` | Root `.env` | Title-job default + omitted chat `model`; Cloud Run via `additional_env_vars` |
| `CORS_ALLOWED_ORIGINS` | Root `.env` (optional) | Extra origins only; localhost + `*.web.app` are automatic |
| `LITELLM_API_KEY` / `LITELLM_BASE_URL` | Root `.env` | API-key models + `make push-secrets` (not Vertex) |
| `FIRESTORE_DATABASE` | Root `.env` | Local FastAPI only. Cloud Run always gets `(default)` from Terraform; deploy scripts do **not** forward this. |
| `FIREBASE_PROJECT_ID` | Root `.env` (optional) | When Firebase project id ≠ `GCP_PROJECT_ID` |
| `JOBS_ENABLED` / `PUBSUB_TOPIC` | Root `.env` (optional **locally**) | Local title jobs only. Cloud Run always sets these via Terraform; `make deploy-backend` does not forward them. |
| `VITE_FIREBASE_*` | `frontend/.env` | Firebase Auth web config (build-time) |
| Infra (`project_id`, `region`, `environment`) | `terraform.tfvars` | Terraform only |
| Firestore + Firebase Admin local auth | `gcloud auth application-default login` | No JSON file needed |
| Firestore on Cloud Run | Terraform runtime SA | Automatic |

Get an API key: [Google AI Studio](https://aistudio.google.com/apikey).

Keep `.env` and `frontend/.env` in their respective examples' variable order and comment layout, preserving configured values. Optional worker/RAG entries stay commented unless local processing is intentionally enabled. The one-hour idle/24-hour authentication-age app-session policy is fixed in code and needs no environment override or extra secret; Firestore TTL is managed by Terraform.

## Firebase Auth (local)

1. Firebase Console → Authentication → enable **Email/Password**, **Google**, **GitHub**.
2. Add a Web app; copy config into `frontend/.env` (`VITE_FIREBASE_API_KEY`, `AUTH_DOMAIN`, `PROJECT_ID`, `APP_ID`).
3. Authorized domains: `localhost` and your Hosting domain.
4. Backend: same ADC as Firestore (`gcloud auth application-default login`) so `firebase-admin` can verify ID tokens.
5. Smoke: sign in → send a message → confirm SSE tokens and a session under `users/{uid}/sessions/` in Firestore.

## Phase 3 title jobs (local)

- Default: `JOBS_ENABLED` is false → API uses `MemoryQueueClient` / `MemoryJobStore` (no Pub/Sub). Chat still writes the truncated fallback title immediately.
- Uncommenting `JOBS_ENABLED=false` (or leaving it unset) locally does **not** pause cloud Pub/Sub or switch Cloud Run to synchronous titles. The deployed API keeps publishing; the worker stays idle only when no messages arrive.
- Optional local worker: `make dev-worker` (port 8081). It does **not** receive the production push subscription (that hits private Cloud Run). Against real GCP from a local API, set `JOBS_ENABLED=true` and `PUBSUB_TOPIC=chat-jobs` in root `.env` (same ADC as Firestore) so the local API publishes to the cloud topic.
- Pub/Sub emulator is optional; for learning, prefer deploying and watching the private worker logs after `make deploy-backend`.

## Vertex chat models (local)

- `GET /models` is public and returns the **Gemini** allowlist. Each entry uses location `global`.
- The SPA picker stores the last choice in `localStorage` (`gcp-chatbot-prefs`) and sends `model` on `/chat` and `/chat/stream`. Transcripts, session lists, and RAG settings are **not** persisted in the browser (RAG prefs live in Firestore `users/{uid}/settings/rag`).
- Omitted `model` uses `LITELLM_MODEL` if that id is on the allowlist, otherwise `vertex_ai/gemini-3.5-flash-lite`.
- Title jobs ignore the picker and always use `LITELLM_MODEL`.

## Phase 4 RAG (local)

- Default: `DOCUMENTS_ENABLED` is false → memory blob/document/vector adapters. Chat still works; Knowledge uploads no-op against memory unless you point at real GCS.
- PDFs may exceed one Layout Parser online call (15 pages / 20 MB). The ingest worker slices the file, calls `process` per slice, and merges chunks. HTML/MD/TXT/images stay single-shot (10 MiB).
- Optional ingest worker: `make dev-ingest` (port 8082). Production pushes hit private Cloud Run, not this process.
- Vertex Vector Search is Terraform-only. Do not set `VERTEX_VECTOR_*` in root `.env` to secretly enable serving.

## Make

```bash
make env
# edit root .env → GCP_PROJECT_ID, LITELLM_MODEL (LITELLM_API_KEY only if not Vertex)
make install
make dev
make test
```

Optional worker processes:

```bash
make dev-worker
make dev-ingest
```

## Emulator integration tests

CI starts Firebase Auth and Firestore emulators. Locally, Java is required for
the Firestore emulator:

```bash
cd frontend
pnpm exec playwright install chromium
cd ..
npx -y firebase-tools@latest emulators:exec \
  --config frontend/firebase.json \
  --project demo-phase4 \
  --only auth,firestore \
  "cd backend && GCLOUD_PROJECT=demo-phase4 uv run pytest -q tests/providers/test_firestore_emulator.py && cd ../frontend && pnpm test:e2e"
```

The browser flow uses the Auth emulator and intercepted deterministic API
responses. Firestore transaction, quota, fence, collection-group, and outbox
contracts run against the real Firestore emulator.

## Environment files

| File | Who reads it |
|------|----------------|
| **Root `.env`** | Make, scripts, FastAPI |
| **`frontend/.env`** | Vite (`VITE_API_BASE_URL`) |
| **`frontend/.firebaserc`** | Firebase CLI (gitignored) |

## CORS / logging

- CORS: localhost + Hosting from `GCP_PROJECT_ID` are automatic; optional `CORS_ALLOWED_ORIGINS` for custom domains. That extra origin is applied to Cloud Run **and** the documents bucket (signed PUT/GET).
- `LOG_LEVEL` via `app/utils/logger.py`


## Authentication and recovery checks

Protected requests now need a Firebase Bearer token **and** an opaque `X-App-Session` token. After explicit email/Google/GitHub sign-in, call `POST /auth/session`; a Firebase refresh token from an old login cannot pass the five-minute authentication freshness requirement. Save only the returned minimal browser metadata. `GET /auth/session` and ordinary requests never reset idle expiry; call `POST /auth/activity` only for actual visible interaction. The server enforces one-hour inactivity and a 24-hour absolute deadline. Existing browsers must sign in again once after rollout.

Run `uv run pytest -q` and `uv run python -m eval.harness` from `backend/`; run `pnpm test`, `pnpm lint`, and `pnpm build` from `frontend/` with pnpm 12.4.1. Firestore transaction integration tests require `FIRESTORE_EMULATOR_HOST`; skipped emulator cases are not proof of production index readiness. Browser emulator smoke tests mock `/auth/session` and verify both authentication headers. Production login/sleep/resume/real-provider smoke checks belong to rollout.

Ingest/reindex get one processing attempt per operation, with no automatic processing retries. A failure exposes manual `POST /documents/{id}/retry` after durable cleanup; Retry creates a fresh operation with one attempt. Its JSON body may omit backend for failed ingestion, but failed reindex requires `vector_backend`. Ineligible/busy/cleanup-pending state returns 409, missing documents 404, invalid or missing required backend 400. Permanent failures need corrected re-upload. Delivery recovery may finalize an interrupted attempt after its lease expires without reprocessing it. Observe `cleanup_pending` before Retry; progress/reconciliation traffic never renews authentication.

The Knowledge popup exposes Chunking settings for the whole user's library. Defaults are Recursive / 512 approximate tokens / 50 overlap; size and overlap are both editable. Strategies are fixed, recursive, paragraph/section-aware, sentence-aware, and semantic. Sizes estimate four characters per token; validation enforces size 64–4096 and overlap 0 ≤ overlap < size. The indexed cap is 1000, including figures. Semantic splitting adds embedding calls and processing time.

`PUT /rag/settings` accepts a complete `chunking` object (`strategy`, `chunk_size`, `chunk_overlap`) alongside the existing optional settings. New uploads cache source-checksummed parsed blocks/figures. Saving chunking preferences durably queues rebuilds on each document's existing backend and applies to future uploads. Rebuilds do not call the parser again. Scheduler recovers interrupted fanout; failed documents still require manual Retry. Legacy documents lacking a parse artifact are excluded from automatic rebuild and should be removed by their owner before rollout. No new `.env` variables are needed: these preferences live in Firestore, not browser storage or environment files.
