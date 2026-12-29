# Deploy (GCP)

## One-time setup

1. GCP project + **billing** + budget alert (~$10–20; Vertex tokens are the main variable cost).
2. Install `gcloud`, Docker, Terraform, Firebase CLI. Docker is required for the default local image push; skip it only if you always use `make deploy-backend BUILD=gcp`.
3. Auth:

```bash
gcloud auth login
gcloud auth application-default login
firebase login
```

4. Root `.env`: app + GCP settings (see `.env.example`). Terraform tfvars stay small (`project_id` / `region` / `environment`).
5. APIs are enabled by **Terraform** on `make tf-bootstrap` (first create) or `make tf-apply` (later).
6. Firebase Hosting is **CLI-only** (not Terraform):
   ```bash
   firebase login          # once per machine
   make ensure-firebase    # or runs automatically inside make deploy-frontend
   ```
   That runs `firebase projects:addfirebase` and writes `frontend/.firebaserc`.

Default region: `asia-south1`.

### Runtime service accounts

Terraform creates:

| SA | Used by | Roles |
|----|---------|-------|
| `gcp-chatbot-run` | API Cloud Run | `aiplatform.user`, `datastore.user`, `firebaseauth.viewer`, `logging.logWriter`; per-secret accessor; title/document topic publisher; bucket-scoped GCS `objectUser`; self `iam.serviceAccountTokenCreator` for signed URLs |
| `gcp-chatbot-worker` | Title worker Cloud Run | `aiplatform.user`, `datastore.user`, `logging.logWriter`; per-secret accessor |
| `gcp-chatbot-ingest` | Ingest worker Cloud Run | `aiplatform.user`, `datastore.user`, `logging.logWriter`, `documentai.apiUser`; per-secret accessor; bucket-scoped GCS `objectUser`; document-topic publisher for reconciliation |
| `gcp-chatbot-pubsub-push` | Pub/Sub OIDC for titles | `roles/run.invoker` on the title worker |
| `gcp-chatbot-docs-push` | Pub/Sub OIDC for ingest | `roles/run.invoker` on the ingest worker |

Cloud Run uses these identities (ADC) — no API keys in the frontend. The worker has **no** `allUsers` invoker binding.

## Terraform

```text
infra/terraform/gcp/
  modules/   # cloud_run, firestore, artifact_registry, secret_manager, iam, pubsub, gcs_documents, vertex_vector_search
  envs/dev/  # composes modules (+ API enablement)
```

```bash
make tf-init
# copy terraform.tfvars.example → terraform.tfvars
# set project_id (+ region/environment if needed)
make tf-bootstrap    # first create only (hello Cloud Run placeholder)
make tf-plan         # uses the live Cloud Run image; fails if nothing is deployed yet
make tf-apply        # keeps the live digest + root .env app knobs
```

### Terraform state policy

Phase 4 intentionally keeps local state. Deployment scripts verify that the
state's project matches `GCP_PROJECT_ID` and create timestamped ignored backups
before apply/destroy. `backend.hcl` is rejected so an old remote backend cannot
silently become authoritative.

Remote state remains an optional future migration. To prepare it:

```bash
make ensure-tfstate
# Review infra/terraform/gcp/envs/dev/backend.hcl, then uncomment:
# backend "gcs" {} in envs/dev/main.tf
make tf-init
```

`ensure-tfstate` creates `gs://$GCP_PROJECT_ID-tfstate` with uniform bucket-level
access and object versioning, then writes the gitignored `backend.hcl`. For a
manual setup, copy `backend.hcl.example`, replace the project ID, and run
`make tf-init`. Terraform will prompt to migrate existing local state; review
that migration before accepting it.

`terraform.tfvars` is infra-only. App env (`LITELLM_MODEL`, `GCP_LOCATION`, …) lives in root `.env` and is passed on `make deploy-backend` **and** `make tf-apply` as `additional_env_vars`. `JOBS_ENABLED` / `PUBSUB_TOPIC` / `JOB_LEASE_SECONDS` / `DOCUMENTS_ENABLED` / document Pub/Sub / GCS / Document AI / Vertex index IDs are Terraform-owned on Cloud Run and are **not** taken from `.env`. CORS: localhost + Hosting URLs from `GCP_PROJECT_ID` are automatic.

### CI gate

PRs run `.github/workflows/ci.yml`: backend pytest + ruff (syntax), frontend lint/test/build, `terraform fmt -check` and `terraform validate`. There is no staging/prod environment — this is the guardrail on `dev`.

### Vertex Vector Search smoke test

A deployed index bills continuously (~$70/month). Keep `enable_vertex_vector_search=false` except for a deliberate loop:

```bash
make vertex-smoke   # prints the steps
# 1. enable_vertex_vector_search = true in terraform.tfvars
# 2. make tf-apply   # wait 10–30 minutes
# 3. make deploy-backend
# 4. reindex one doc onto Vertex and chat
# 5. set the flag false and make tf-apply to undeploy
```

### DLQ replay

```bash
make dlq-list     # sample chat-jobs-dlq-pull and document-jobs-dlq-pull
make dlq-replay   # prints seek/republish guidance
```

Do not ACK poison messages from the browser. Fix the worker, then replay.

### Document reconciler

Cloud Scheduler POSTs to the private ingest worker `POST /internal/reconcile` every five minutes (OIDC, Cloud Run invoker only). The sweep drains unpublished outbox rows and uses a paginated `documents` collection-group query to re-drive stale `queued` / `processing` / `deleting` operations without relying on parent `users` documents. Stale uploads are hard-deleted and release quota. Signed-in users can also hit `POST /documents/reconcile` for their own uid. Scheduler OIDC `audience` must be the ingest service URI (no path), same rule as Pub/Sub push.

Ingest/reindex now get one processing attempt per operation. Re-driving an already-attempted operation finalizes failure without parsing/embedding again. Failed records are not automatically restarted; cleanup recovery continues, then eligible users can select **Retry processing** for a fresh single-attempt operation.

### Secret rotation

`make push-secrets` writes a new Secret Manager version. Cloud Run mounts `latest`, but a running revision keeps the value it started with. After rotating:

1. `make push-secrets`
2. `make deploy-backend` (or start a new Cloud Run revision) so API + workers pick up the new version
3. Confirm `/health` and a title job still succeed

Suggested order: APIs + placeholder Cloud Run (`make tf-bootstrap`) → first real image (`make deploy-backend`) → Pub/Sub push subscription is already in the same Terraform → `firebase deploy` for Hosting.

`cloud_run_image` has **no hello default**. A bare `terraform apply` would otherwise replace a digest-pinned revision with Cloud Run's public hello image and wipe `additional_env_vars`. First create is `make tf-bootstrap` (hello, refused if a real image is already live). `gcloud run services describe` failures other than NOT_FOUND are fatal — auth/network errors must not look like “service missing”. Later `make tf-apply` reads the currently deployed API image. `make deploy-backend` pins a new Artifact Registry digest. The worker does **not** override container `command` on the hello placeholder (it has no `uvicorn`). After a real image, Terraform starts the worker with `/app/.venv/bin/uvicorn app.worker.main:app` — Cloud Run `command` is resolved against a default PATH, not the image `PATH`. `make tf-destroy` will not apply hello over a live service if describe fails.

### Cost labels

Terraform applies GCP resource labels so Billing can filter this chatbot when others share the project:

| Label | Example | Applied via |
|-------|---------|-------------|
| `env` | `dev` | provider `default_labels` + tfvars `environment` |
| `app` | `chatbot` | provider `default_labels` + tfvars `app_name` |
| `managed_by` | `terraform` | provider `default_labels` |
| `service` | `cloud-run`, `cloud-run-worker`, `cloud-run-ingest`, `pubsub`, `pubsub-documents`, `gcs-documents`, `artifact-registry`, `secret-manager`, `vertex-vector-search` | per module |

**Labeled resources:** Cloud Run (API + title worker + ingest), Artifact Registry, Secret Manager, Pub/Sub topics/subscriptions (title + documents), GCS documents bucket, Vertex Vector Search (only when the module `count` is 1). Document AI processor is unlabeled if the resource does not accept labels.

**Not labeled (API limitation):** API enablement, Firebase project/web app, Firestore DB and vector **index**, service accounts.

**In Billing:** Reports → Group/Filter by label → `labels.app:chatbot` (or `labels.env:dev`).

**LLM tokens:** Resource labels on Cloud Run do **not** tag Vertex/Gemini token SKUs.

- `LITELLM_MODEL=gemini/…` + API key → AI Studio billing; **no** GCP request labels.
- `LITELLM_MODEL=vertex_ai/…` + ADC/SA → app sends `labels={env,app,service=llm}` on each call (see `COST_LABEL_APP` / `ENVIRONMENT`); those **do** appear in GCP Billing after ~24–48h.

Firebase Hosting spend still shows under Firebase/Hosting product lines (not `labels.app`).

Monitoring is explicit: when `enable_monitoring=true`,
`monitoring_notification_email` must be nonempty or Terraform rejects the
configuration. Set `enable_monitoring=false` when notification policies are
intentionally disabled. Alert filters are scoped to this app's Cloud Run
services and Pub/Sub subscriptions.

## Backend (Cloud Run API + title worker + ingest)

Dockerfile: `uv sync --frozen`, port **8080**, default CMD uvicorn API. Workers use the **same image**; after `make deploy-backend`, Terraform sets `command` to `/app/.venv/bin/uvicorn` (Cloud Run does not search the image `PATH` for `command`) and `args` to `app.worker.main:app` (titles) or `app.worker.ingest:app` (documents). `make tf-bootstrap` leaves that override off so the hello placeholder can listen on 8080.

`make deploy-backend` **builds on this machine** (`docker buildx --platform linux/amd64 --provenance=false --sbom=false --push`) and pins the Artifact Registry digest so Cloud Run rolls. Apple Silicon still needs those amd64 buildx flags on the local path; a default `docker build` is arm64 and Cloud Run rejects the OCI index.

The deploy script writes a saved Terraform plan and applies that exact plan.
Automation may set `TF_AUTO_APPROVE=1` to retain the noninteractive direct-apply
path.

Opt into **Cloud Build in GCP** when you do not want a local Docker daemon (or want a guaranteed linux/amd64 builder):

```bash
make deploy-backend              # local docker push (default)
make deploy-backend BUILD=gcp    # uploads backend/ only (see backend/.gcloudignore), builds in GCP
make show-outputs
```

`BUILD=gcp` is not a git push of the monorepo. Cloud Build zips `backend/` (minus `.venv`, tests, `.env`) to a GCS source bucket, then pushes the image to Artifact Registry. First Cloud Build needs `make tf-bootstrap` (Cloud Build API + Artifact Registry writer IAM). Local `make build-backend` remains a no-push local tag.

Cloud Run gets:
- **Infra env from Terraform:** `GCP_PROJECT_ID`, `FIRESTORE_DATABASE`, `JOBS_ENABLED=true`, `PUBSUB_TOPIC=chat-jobs`, `DOCUMENTS_ENABLED=true`, `DOCUMENT_PUBSUB_TOPIC=document-jobs`, `GCS_DOCUMENTS_BUCKET`, `DOCUMENT_AI_PROCESSOR`, Vertex index env (empty unless the flag is on), labels, secrets mounts
- **App env from root `.env`:** `LITELLM_MODEL`, `GCP_LOCATION`, … via `additional_env_vars`
- **CORS:** localhost + `https://{GCP_PROJECT_ID}.web.app` (and `.firebaseapp.com`) built in the API; optional `CORS_ALLOWED_ORIGINS` for custom domains

API Cloud Run stays **publicly invokable** for the SPA; Phase 2 locks chat/session routes with **Firebase Auth** (Bearer ID tokens). Request timeout defaults to `300s` for SSE.

Worker Cloud Run is **private**. Pub/Sub pushes to `/internal/pubsub/title` with an OIDC token from `gcp-chatbot-pubsub-push`. Set `audience` to the worker **service URI** (no path) — Cloud Run IAM checks `aud` against the origin, not `/internal/pubsub/title`. Failed deliveries retry then land on `chat-jobs-dlq`. Timing is staggered: worker timeout **90s** < ack deadline **120s** < job lease **180s** (`JOB_LEASE_SECONDS` on Cloud Run). `max_delivery_attempts` is **20**. The worker returns **503** when a lease is held so Pub/Sub does not ACK a still-running job. Permanent failures (deleted session) return **200** `failed_permanent` so they do not consume the DLQ budget.

`LITELLM_API_KEY` is mounted from Secret Manager when using API-key models (not plain `--set-env-vars`). Skip for `vertex_ai/*`. Firebase Auth does **not** use `make push-secrets`.

### Pub/Sub title jobs

1. After the first successful assistant turn, the API publishes `{ job_id: title:{session_id}, … }` to `chat-jobs`.
2. Push subscription invokes the worker with OIDC `audience` = worker service URI; job status is stored under `users/{uid}/jobs/{job_id}`.
3. Worker writes the LLM title onto `users/{uid}/sessions/{session_id}` (`title_source=llm`).
4. Duplicate deliveries ACK with 200 once status is `succeeded`. A live lease returns 503 so Pub/Sub retries. A deleted session ACKs with 200 `failed_permanent`. A later chat turn republishes a stranded `queued` job and requeues a `failed` job before publish.

Smoke after deploy: send a first message in a new chat → check Cloud Logging for the worker → confirm the sidebar title updates on the next session list refresh.

### Document ingest jobs

Private ingest Cloud Run (`gcp-chatbot-ingest`) is 2 CPU / 2Gi with concurrency 1. The application deadline is **450s**, then Cloud Run timeout **480s** < ack **600s** < lease **780s**. A background heartbeat renews the lease and stale workers stop writing when their fence is lost. Push endpoint `/internal/pubsub/document`, OIDC audience = ingest service URI. Same HTTP mapping as titles (200 ACK / 503 lease / 500 transient / 400 malformed).

Allowed uploads: PDF (up to 100 MiB; current safety cap **400** pages pending measured production latency), HTML/Markdown/TXT and JPEG/PNG/WebP/AVIF (10 MiB), 25 docs/user. HEIC/HEIF are rejected because the container lacks a decoder. Layout Parser runs in `us`. PDFs over 15 pages or 20 MB are split into online-process slices and merged; truncation is visible in document metadata. Standalone images skip DocAI and are embedded as figures.

Embeddings request labels use `service=embeddings`. Chat stays `service=llm`.

### Vertex Vector Search (opt-in)

`enable_vertex_vector_search` defaults **false**. A deployed index bills ~$0.094/hour (~$70/month) with **no scale-to-zero**. Keep the flag false in `terraform.tfvars`.

Smoke then remove serving cost:

1. Set `enable_vertex_vector_search=true` (`-var` or tfvars), `make tf-apply` (index create can take a long time).
2. Cloud Run gets the index, endpoint resource, endpoint-specific public domain, and deployed index ID. Redeploy/apply so API + ingest see them.
3. Re-index one doc to Vertex, chat, confirm retrieval. `GET /rag/backends` should list Vertex.
4. Set the flag **false**, `make tf-apply` — Terraform undeploys then destroys index/endpoint. Meter stops.
5. Docs still tagged `vector_backend=vertex` need re-index back to Firestore (or they are invisible).

Do not auto-deploy from the UI picker. Do not forward this flag from root `.env`.

### Firebase Auth (deploy)

1. Enable Identity Toolkit API (Terraform `identitytoolkit.googleapis.com`) / Auth in Firebase Console.
2. Sign-in methods: Email/Password, Google, GitHub (GitHub OAuth client secret in Firebase Console only).
3. Set `VITE_FIREBASE_*` in `frontend/.env`, rebuild Hosting (`make deploy-frontend`).
4. Cloud Run API runtime SA uses ADC plus `roles/firebaseauth.viewer`: revocation checking reads the Firebase user record. No Auth secret mount is needed.
5. History path: `users/{uid}/sessions/{session_id}/messages` (Phase 1 flat `sessions/*` not migrated).

### LiteLLM

- Always `LiteLLMClient`
- Configure in root `.env` (`LITELLM_MODEL`, `GCP_LOCATION`; or `LITELLM_API_KEY` / optional `LITELLM_BASE_URL` for API-key models)
- Local: FastAPI reads `.env`; Cloud Run: same vars injected on `make deploy-backend`
- **Vertex:** no API key — ADC / Cloud Run SA. Chat picker uses `GET /models` (**Gemini only** so RAG can pass figure images). Title jobs still use `LITELLM_MODEL`. Embeddings use `vertex_ai/gemini-embedding-2` (768-d, `global`) with request label `service=embeddings`.

### Firestore

- Always Firestore
- Cloud Run: runtime SA (`roles/datastore.user`) — automated by Terraform
- Local: ADC or optional `GOOGLE_APPLICATION_CREDENTIALS`
- Vector indexes on `users/{uid}/rag_chunks` are **COLLECTION** scope (not collection-group) and **not** Terraform resources. `make tf-apply` / `make deploy-backend` run `scripts/ensure_firestore_vector_indexes.sh` (idempotent; 409 already-exists is success). Manual: `make ensure-firestore-indexes`.

## Frontend (Firebase Hosting)

- Config in **`frontend/`** (`firebase.json`, gitignored `.firebaserc` from `.firebaserc.example`)
- Serves `frontend/dist` (`"public": "dist"` when deploying from `frontend/`)
- SPA rewrite → `/index.html`
- `VITE_API_BASE_URL` and `VITE_FIREBASE_*` are **build-time** (in `frontend/.env`) — rebuild/redeploy after API URL or Auth config changes

```bash
# set VITE_API_BASE_URL in frontend/.env (Cloud Run URL from make show-outputs)
make deploy-frontend   # builds then firebase deploy from frontend/
```

Add Hosting origin is automatic from `GCP_PROJECT_ID`. For a custom domain, set `CORS_ALLOWED_ORIGINS` in root `.env` and `make deploy-backend`.

### Custom Domain (Cloudflare + Firebase Hosting)

To use a custom domain like `gcpchatbot.skt27182.com` (purchased on Cloudflare):

1. **Firebase Hosting Setup:**
   - Go to Firebase Console → **Build** → **Hosting** → **Add custom domain**.
   - Enter `gcpchatbot.skt27182.com`.
2. **Cloudflare DNS Records:**
   - Add `CNAME` record: Name `gcpchatbot`, Target `https://{GCP_PROJECT_ID}.web.app` (or `A` records provided by Firebase).
   - Set **Proxy Status to DNS Only (Grey Cloud)** while Firebase verifies ownership and issues the SSL cert.
   - Add `TXT` record if requested by Firebase for domain verification.
3. **Firebase Auth:**
   - Go to Firebase Console → **Authentication** → **Settings** → **Authorized domains**.
   - Add `gcpchatbot.skt27182.com`.
4. **CORS (API + documents bucket):**
   - Add `CORS_ALLOWED_ORIGINS=https://gcpchatbot.skt27182.com` in root `.env`.
   - Run `make tf-apply` (or `make deploy-backend`) so Cloud Run **and** the private documents bucket allow that origin. Signed PUT/GET from the SPA hits GCS directly; API CORS alone is not enough.

## Secrets

**Terraform does not store your real API key.** It only:

1. Creates Secret Manager secret `litellm-api-key` (placeholder version)
2. Creates Cloud Run runtime SA with **per-secret** `secretAccessor` (not project-wide) + `datastore.user`
3. Mounts `LITELLM_API_KEY` on Cloud Run from that secret (`latest`)

You push the real key once (or when rotating) — **only for API-key models**, not Vertex:

```bash
# LITELLM_API_KEY must be set in root .env
make push-secrets
```

### Deploy flow

```bash
make tf-bootstrap    # first create: APIs + SA, Firestore, secrets, hello Cloud Run
make push-secrets    # .env LITELLM_API_KEY → Secret Manager (skip if Vertex-only)
make deploy-backend          # local docker buildx --push + terraform apply
# make deploy-backend BUILD=gcp  # optional: Cloud Build in GCP instead of local Docker
make show-outputs    # paste VITE_API_BASE_URL into frontend/.env
make deploy-frontend # Firebase CLI (auto ensure-firebase)
# later infra-only changes: make tf-apply  (keeps the live image digest)
```

### Teardown (stop cost)

```bash
# A) Remove chatbot infra; keep the GCP project
make tf-destroy CONFIRM="$GCP_PROJECT_ID"

# B) Delete the whole GCP project (near-zero further cost)
make delete-project CONFIRM=yes
```

`tf-destroy` never performs a broad apply first; it requires the exact project
ID and backs up local state. `delete-project` also backs up/removes local
`terraform.tfstate`, stale backend metadata, and `.firebaserc` when it pointed
at that project. Prefer **B** if this project exists only for the chatbot.

### Local vs Cloud Run auth

| Concern | Local | Cloud Run |
|---------|-------|-----------|
| LiteLLM API key | `LITELLM_API_KEY` in root `.env` (API-key models) | Secret Manager mount (`make push-secrets`) |
| Vertex | ADC / no key | Cloud Run runtime SA |
| Firestore | `gcloud auth application-default login` (or SA JSON path) | Runtime SA from Terraform — **no JSON file** |


## Production session/recovery release gate

This release intentionally forces existing browsers to sign in again. Before deployment, the owner deletes all historical library documents and confirms completion. Drain document jobs/outbox and keep uploads paused throughout the audit/release window. No historical failure migration is required. Workers remain private; `enable_vertex_vector_search=false` remains in force.

1. Pass backend tests, frontend tests/lint/build, evaluation, Terraform formatting and validation. Preserve the Firebase viewer role, generation-guarded GCS deletion and Cloud Build source-bucket preflight fixes.
2. Resolve the project/database/documents bucket from the verified deployment configuration. Confirm no document metadata and no queued/running document jobs or pending document outbox. Check Pub/Sub subscription backlog and in-flight deliveries/DLQ separately; the metadata audit is not a Pub/Sub drain check.
3. From `backend/`, run the orphan audit below. Inspect its report before adding `--cleanup`. Cleanup requires the empty/drained metadata gate, verifies bucket project ownership, rechecks live references before each removal and uses object generation / Firestore update-time preconditions. Unknown paths are reported and preserved. Keep the JSON report (including any partial cleanup failure). Vertex serving must remain undeployed; this helper audits its Firestore sidecars, not a live Vertex index.

   ```bash
   uv run python -m app.providers.maintenance.gcp_audit \
     --project "$GCP_PROJECT_ID" --database '(default)' \
     --bucket "$DOCUMENTS_BUCKET" --report /private/tmp/chatbot-orphan-audit.json
   # After inspecting confirmed orphans and verifying the release gate:
   # repeat with --cleanup and a separate cleanup report.
   ```

4. Save current API/title/ingest image digests, revisions, Firebase Hosting release, and Terraform state backup. Apply the auth-session TTL (`auth_sessions.purge_after`) and cleanup collection-group index; create the COLLECTION vector index on `document_id`, `generation`, and 768-dimensional `embedding` using the existing index script. A create/409 response does not prove readiness. Verify with a real query:

   ```bash
   uv run python -m app.providers.maintenance.verify_firestore \
     --project "$GCP_PROJECT_ID" --database '(default)'
   ```

   The check requires ACTIVE TTL and a successful filtered nearest-neighbor query without writing data. Retry only while the new configuration is building; do not enable normal uploads before it passes.
5. Deploy API/workers with immutable image digests, then Firebase Hosting. Smoke-test fresh login, forced legacy sign-in, idle/daily warnings and expiry, active use, sleep/resume, multiple tabs/devices, upload/duplicate preservation, scoped retrieval, reindex, transient Retry, permanent failure, deletion/quota reuse and cleanup reconciliation. Use controlled test sessions/fixtures for deadline boundaries; do not change production timeout policy to shorten a test.
6. On failed release checks, remove smoke-test documents and drain their work before restoring saved releases. Resume uploads only after acceptance passes. Inspect auth 401s, attempts, cleanup backlog and reconciliation logs after release.

Until the owner confirms historical deletion and the live drain/index/smoke gates pass, implementation and local verification are complete independently of production deployment.


### 2026-10-02 implementation verification

Local gates passed: **135 backend tests**, **17 frontend tests**, frontend lint/production build, the CI syntax/undefined-name check, Terraform formatting/validation, and the two-case RAG evaluation (recall and citation precision 1.0). Three Firestore emulator integration cases were skipped because the emulator was not running. The frontend build retains its existing bundle-size warning.

The read-only GCP audit of `spring-iris-503817-c0` / `(default)` found zero library documents, zero queued/running document job records, zero pending document outbox records, and zero orphan/unknown blobs or vector rows. Report: `/private/tmp/chatbot-orphan-audit-2026-10-02.json`. No cleanup was needed. Pub/Sub drain, live generation-index/TTL readiness, deployment and production browser/API smoke tests remain release gates. Upload-pause confirmation is pending; the live release has not been changed.

### 2026-10-02 deployment preparation

The owner requested deployment using local Docker. Image `api:release-20261002-local-amd64` was built for linux/amd64 without attestations and pushed at digest `sha256:7bcfff17d369b2d851ccbf0aa25895ec97dbea90437ab729e84702492de0ae28`. The earlier Cloud Build job `146d91db-db40-487d-b446-2371d003b8ee` was cancelled after that instruction. The library audit remains empty; all four worker/DLQ subscriptions had zero unacknowledged messages over the latest five monitoring samples. Auth-session TTL is ACTIVE and a real generation-filtered vector query passed after preparing the new Firestore resources. Backend 135/3 skipped, frontend 17, lint/build, static checks and evaluation passed again.

Rollback release identifiers, queue/audit reports and the reviewed backend plan are saved under `/private/tmp/chatbot-release-2026-10-02`; Terraform state backups are under `infra/terraform/gcp/envs/dev/.state-backups/`. The native Node Firebase CLI replaces the incompatible installed Intel-only binary for this release. Application deployment and live smoke checks remain pending the upload-pause confirmation required above.

### 2026-10-02 production release completed

The owner confirmed uploads were paused and authorized proceeding. The final pre-switch library audit was empty. The reviewed Terraform release was applied with a fresh state backup, then Firebase Hosting was deployed using the native CLI. All three services use the locally built immutable digest recorded above:

| Component | Release |
|-----------|---------|
| API | `gcp-chatbot-api-00023-bm7` |
| Ingest worker | `gcp-chatbot-ingest-00006-l4n` |
| Title worker | `gcp-chatbot-worker-00017-tgm` |
| Firebase Hosting | `296d9210d352f8a2` (released 2026-10-02 18:06:51 IST) |

**22 live checks passed** using an isolated verified-email test account: public/protected routes, fresh authentication, one-hour idle/24-hour absolute limits, activity renewal, independent-device and idempotent logout, signed upload, Pub/Sub processing, duplicate preservation, scoped retrieval/citations, generation switch/retirement, signed-URL deadline caps, deletion, SSE deadline closure, refusal to revive idle/daily expiry, browser reload without session recreation, idle warning action, shared-tab logout, missing/expired metadata restoration, offline expiry, permanent failures, fresh transient Retry budgets, required failed-reindex backend and omitted/empty/off document scope. Deadline boundaries and terminal transient recovery used only controlled test-owned session/document fixtures; production policy was not shortened or changed. Email/password was exercised live; Google/GitHub provider sign-in was not performed in these smoke tests. Exhaustion/crash/conflict cases remain covered by the backend regression suite rather than injected into production workers.

Workers remain private; Vertex serving remains disabled. The reconciliation scheduler is ENABLED with the ingest service URI as its OIDC audience, and its scheduled attempt succeeded. No new-release 5xx/error logs were found during the checks; all worker/DLQ backlog samples remained zero. Smoke documents were deleted through the API, their jobs finished, and the temporary Firebase/Firestore test account and local credentials were removed. The final audit confirmed zero documents, pending document work, orphan blobs/vectors or unknown objects. Post-release audit and detailed results are under `/private/tmp/chatbot-release-2026-10-02`. Existing browsers must sign in again once to establish tracked app sessions. Uploads may resume.

### 2026-10-02 embedding hotfix and document recovery

The owner's two subsequent PDFs exposed Gemini Embedding 2's combined-input behavior (`embedding count 1 != 16`). The adapter now requests independent chunk/figure embeddings with bounded concurrency and cancellation. Local Docker built/pushed `api:release-20261002-embedding-fix-amd64`, pinned at `sha256:233a27b5e1697c49316880d1d78dcee32297e8b84397479ff20bccbd4736fddb`.

| Service | Ready revision, 100% traffic |
|---------|-----------------------------|
| API | `gcp-chatbot-api-00024-f5r` |
| Title worker | `gcp-chatbot-worker-00018-k6w` |
| Ingest worker | `gcp-chatbot-ingest-00007-vpb` |

Both failed documents were recovered through `DocumentService.retry`, preserving their sources and allocating new operations, generation 2 and fresh attempt budgets. `2006.16362v2.pdf` is Ready with 18 chunks/vectors; `1706.03762v7.pdf` is Ready with 17. Both jobs succeeded on attempt 1, have no pending cleanup/error, and each returned three active-generation hits in a real Firestore vector query. These PDFs produced no figure chunks; image embedding coverage came from two real synthetic PNG requests. The provider check also verified 18 independent text vectors and a query vector, all 768-dimensional. Backend verification: 141 passed, 3 emulator-only skipped; Ruff and Terraform formatting/validation passed. Frontend assets are unchanged.

The deployment also reproduced unnecessary IAM replacements from deferred project-number reads. Pub/Sub/Scheduler now receive the root-resolved project number. A dry-run image-change plan confirms only three Cloud Run updates and zero IAM replacements; it was not applied. Hotfix/recovery evidence is saved under `/private/tmp/chatbot-embedding-*`. Workers remain private; Vertex serving remains disabled. The library now contains the owner's recovered documents; the earlier empty-library migration gate is not a requirement for routine hotfixes.

### 2026-10-02 manual-only document Retry deployed

The owner replaced the five-attempt policy with one processing attempt per ingest/reindex operation. A failed first attempt now persists Failed/cleanup state and offers eligible manual Retry after cleanup. Retained-source, permanent-error, reindex backend-selection and ownership rules remain enforced. Document embedding calls disable both the adapter retry loop and LiteLLM retries; Document AI processing disables SDK retries. Crash redelivery and reconciliation finalize abandoned attempts without processing again; deletion and transport recovery remain reliable.

Local Docker image `api:release-20261002-manual-retry-amd64` is pinned at `sha256:a68eece979e1db3a1027b282bfd8e445e418bffa508b800a963173020990676e`. All services serve 100% traffic on ready revisions: API `gcp-chatbot-api-00025-f6q`, title `gcp-chatbot-worker-00019-gtm`, ingest `gcp-chatbot-ingest-00008-xxc`. Firebase Hosting version `9421e631c28bf393` was released at 2026-10-02 18:40:35 IST with the interrupted-attempt/manual Retry wording. The Terraform apply changed only these three Cloud Run services and replaced no IAM bindings.

Verification: backend 146 passed / 3 emulator-only skipped; frontend 17 passed, lint/build with direct pnpm 12.4.1; Ruff passed. Real Gemini checks again returned 18 independent text embeddings, two image embeddings and one query embedding. An isolated live fixture representing an interrupted first attempt became retryable Failed with attempts=1 and its source retained. Manual Retry created a fresh operation, reached Ready at generation 2 with attempts=1, and stale delivery did not restart processing. The fixture was deleted through the document service and its tenant metadata removed. Both owner PDFs remain Ready at generation 2, with 18 and 17 chunks. Evidence is under `/private/tmp/chatbot-manual-retry-*`.

### 2026-10-03 library chunking and reusable parse artifacts deployed

The owner removed the legacy PDFs; the pre-release audit verified no documents, active document jobs, pending outbox, orphan blobs/vectors or unknown objects. New Knowledge settings are global per user/library: Recursive by default, 512 approximate tokens and 50 overlap, with both numeric fields editable and five strategies (fixed, recursive, paragraph/section-aware, sentence-aware, semantic). Preferences live in Firestore and apply to future uploads. New PDFs retain checksum-keyed parsed blocks/figures; settings changes rebuild from that artifact, without another Document AI parse. Indexed chunks/figures are capped at 1000. Legacy artifacts are not migrated. No new environment variables are required.

Prepare `settings.rebuild_pending`'s COLLECTION_GROUP field index before the first feature release (`make tf-apply` keeps the live image). The read-only `app.providers.maintenance.verify_firestore` command now requires that index to be READY and exercises its real query, along with generation vector filtering and auth-session TTL. Settings updates use Firestore transactions; pending fanout survives process restarts, and stale revisions cannot clear newer rebuild work. The one-attempt/manual Retry policy is unchanged.

Final local Docker tag `api:release-20261003-chunking-amd64` is pinned at `sha256:8a036911b7211a94f5670f0790c2ab32a14db233455d2ab329a592b9beb5271a`. Reviewed image plans changed exactly three services, with no IAM replacement:

| Component | Final release, 100% traffic |
|-----------|----------------------------|
| API | `gcp-chatbot-api-00027-fx8` |
| Title worker | `gcp-chatbot-worker-00021-dfj` |
| Ingest worker | `gcp-chatbot-ingest-00010-btw` |
| Firebase Hosting | `91edd3d145216b5d` (2026-10-03 11:46:50 IST) |

Verification: **171 backend tests passed**, three Firestore emulator-only tests skipped; **22 frontend tests passed**; frontend lint/build, backend syntax/undefined-name checks and Terraform formatting/validation passed. The existing frontend bundle-size warning remains. Real Firestore checks verified concurrent partial settings updates, revision fencing, rebuild discovery, generation filtering and active auth TTL. Isolated deployed PDFs passed all five cached rebuild strategies, old-vector retirement, future-upload preferences and grounded active-generation citations. All seven initial processing operations succeeded on attempt 1. Worker logs show exactly one parse for each checked PDF across its rebuilds. A final large-chunk check retained two indexed pages in one chunk.

The hosted browser verified trusted typing, exact Save values, reload persistence and mobile scrolling. That check reproduced an auth activity capture bug missed by standalone previews; activity publication now runs in a coalesced next task after input handling, guarded by session generation/disposal. Unsaved drafts survive settings refreshes. See the dated lessons entries for this fix, semantic boundaries and page coverage. Workers remain private; Vertex serving remains disabled. Release plans, rollback identifiers and provider/browser reports are under `/private/tmp/chatbot-chunking-release`.

All three smoke PDFs were deleted through the API; source/cache objects, vectors, metadata and active jobs reached zero before their test accounts and local credentials were removed. The final project audit found zero documents, active document jobs, pending document outbox, orphan blobs/vectors or unknown objects. Latest samples for all four worker/DLQ subscriptions were zero. No final-revision error/5xx logs were found during verification. Normal uploads may resume.
