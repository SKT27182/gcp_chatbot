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
| `gcp-chatbot-run` | API Cloud Run | `aiplatform.user`, `datastore.user`, `secretmanager.secretAccessor`, `logging.logWriter` + topic `pubsub.publisher` |
| `gcp-chatbot-worker` | Worker Cloud Run | same data/LLM roles as API |
| `gcp-chatbot-pubsub-push` | Pub/Sub OIDC only | `roles/run.invoker` on the worker (no project-wide roles) |

Cloud Run uses these identities (ADC) — no API keys in the frontend. The worker has **no** `allUsers` invoker binding.

## Terraform

```text
infra/terraform/gcp/
  modules/   # cloud_run, firestore, artifact_registry, secret_manager, iam, pubsub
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

`terraform.tfvars` is infra-only. App env (`LITELLM_MODEL`, `GCP_LOCATION`, …) lives in root `.env` and is passed on `make deploy-backend` **and** `make tf-apply` as `additional_env_vars`. `JOBS_ENABLED` / `PUBSUB_TOPIC` / `JOB_LEASE_SECONDS` are Terraform-owned on Cloud Run and are **not** taken from `.env`. CORS: localhost + Hosting URLs from `GCP_PROJECT_ID` are automatic.

Suggested order: APIs + placeholder Cloud Run (`make tf-bootstrap`) → first real image (`make deploy-backend`) → Pub/Sub push subscription is already in the same Terraform → `firebase deploy` for Hosting.

`cloud_run_image` has **no hello default**. A bare `terraform apply` would otherwise replace a digest-pinned revision with Cloud Run's public hello image and wipe `additional_env_vars`. First create is `make tf-bootstrap` (hello, refused if a real image is already live). `gcloud run services describe` failures other than NOT_FOUND are fatal — auth/network errors must not look like “service missing”. Later `make tf-apply` reads the currently deployed API image. `make deploy-backend` pins a new Artifact Registry digest. The worker does **not** override container `command` on the hello placeholder (it has no `uvicorn`). After a real image, Terraform starts the worker with `/app/.venv/bin/uvicorn app.worker.main:app` — Cloud Run `command` is resolved against a default PATH, not the image `PATH`. `make tf-destroy` will not apply hello over a live service if describe fails.

### Cost labels

Terraform applies GCP resource labels so Billing can filter this chatbot when others share the project:

| Label | Example | Applied via |
|-------|---------|-------------|
| `env` | `dev` | provider `default_labels` + tfvars `environment` |
| `app` | `chatbot` | provider `default_labels` + tfvars `app_name` |
| `managed_by` | `terraform` | provider `default_labels` |
| `service` | `cloud-run`, `cloud-run-worker`, `pubsub`, `artifact-registry`, `secret-manager` | per module |

**Labeled resources:** Cloud Run (API + worker), Artifact Registry, Secret Manager, Pub/Sub topics/subscriptions.

**Not labeled (API limitation):** API enablement, Firebase project/web app, Firestore DB (only Resource Manager tags, not simple labels), service accounts.

**In Billing:** Reports → Group/Filter by label → `labels.app:chatbot` (or `labels.env:dev`).

**LLM tokens:** Resource labels on Cloud Run do **not** tag Vertex/Gemini token SKUs.

- `LITELLM_MODEL=gemini/…` + API key → AI Studio billing; **no** GCP request labels.
- `LITELLM_MODEL=vertex_ai/…` + ADC/SA → app sends `labels={env,app,service=llm}` on each call (see `COST_LABEL_APP` / `ENVIRONMENT`); those **do** appear in GCP Billing after ~24–48h.

Firebase Hosting spend still shows under Firebase/Hosting product lines (not `labels.app`).

## Backend (Cloud Run API + worker)

Dockerfile: `uv sync --frozen`, port **8080**, default CMD uvicorn API. Worker uses the **same image**; after `make deploy-backend`, Terraform sets `command` to `/app/.venv/bin/uvicorn` (Cloud Run does not search the image `PATH` for `command`) and `args` to `app.worker.main:app --host 0.0.0.0 --port 8080`. `make tf-bootstrap` leaves that override off so the hello placeholder can listen on 8080.

`make deploy-backend` **builds on this machine** (`docker buildx --platform linux/amd64 --provenance=false --sbom=false --push`) and pins the Artifact Registry digest so Cloud Run rolls. Apple Silicon still needs those amd64 buildx flags on the local path; a default `docker build` is arm64 and Cloud Run rejects the OCI index.

Opt into **Cloud Build in GCP** when you do not want a local Docker daemon (or want a guaranteed linux/amd64 builder):

```bash
make deploy-backend              # local docker push (default)
make deploy-backend BUILD=gcp    # uploads backend/ only (see backend/.gcloudignore), builds in GCP
make show-outputs
```

`BUILD=gcp` is not a git push of the monorepo. Cloud Build zips `backend/` (minus `.venv`, tests, `.env`) to a GCS source bucket, then pushes the image to Artifact Registry. First Cloud Build needs `make tf-bootstrap` (Cloud Build API + Artifact Registry writer IAM). Local `make build-backend` remains a no-push local tag.

Cloud Run gets:
- **Infra env from Terraform:** `GCP_PROJECT_ID`, `FIRESTORE_DATABASE`, `JOBS_ENABLED=true`, `PUBSUB_TOPIC=chat-jobs`, labels, secrets mounts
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

### Firebase Auth (deploy)

1. Enable Identity Toolkit API (Terraform `identitytoolkit.googleapis.com`) / Auth in Firebase Console.
2. Sign-in methods: Email/Password, Google, GitHub (GitHub OAuth client secret in Firebase Console only).
3. Set `VITE_FIREBASE_*` in `frontend/.env`, rebuild Hosting (`make deploy-frontend`).
4. Cloud Run runtime SA + ADC is enough for `firebase-admin` token verify — no Auth secret mount.
5. History path: `users/{uid}/sessions/{session_id}/messages` (Phase 1 flat `sessions/*` not migrated).

### LiteLLM

- Always `LiteLLMClient`
- Configure in root `.env` (`LITELLM_MODEL`, `GCP_LOCATION`; or `LITELLM_API_KEY` / optional `LITELLM_BASE_URL` for API-key models)
- Local: FastAPI reads `.env`; Cloud Run: same vars injected on `make deploy-backend`
- **Vertex:** no API key — ADC / Cloud Run SA. Chat picker uses `GET /models` (Vertex allowlist: Gemini, GPT-OSS, Llama, DeepSeek, Qwen, Gemma). Enable open/partner MaaS models once in Model Garden; Gemini is available with `roles/aiplatform.user`. Title jobs still use `LITELLM_MODEL`. If a new MaaS model 429s after Enable, request quota in IAM & Admin → Quotas.

### Firestore

- Always Firestore
- Cloud Run: runtime SA (`roles/datastore.user`) — automated by Terraform
- Local: ADC or optional `GOOGLE_APPLICATION_CREDENTIALS`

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
4. **Backend CORS:**
   - Add `CORS_ALLOWED_ORIGINS=https://gcpchatbot.skt27182.com` in root `.env`.
   - Run `make deploy-backend` to apply CORS settings to Cloud Run.

## Secrets

**Terraform does not store your real API key.** It only:

1. Creates Secret Manager secret `litellm-api-key` (placeholder version)
2. Creates Cloud Run runtime SA with `secretmanager.secretAccessor` + `datastore.user`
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
make tf-destroy

# B) Delete the whole GCP project (near-zero further cost)
make delete-project CONFIRM=yes
```

`delete-project` also backs up/removes local `terraform.tfstate` (and `.firebaserc` if it pointed at that project) so the next project is not stuck on orphaned state. Prefer **B** if this project exists only for the chatbot.

### Local vs Cloud Run auth

| Concern | Local | Cloud Run |
|---------|-------|-----------|
| LiteLLM API key | `LITELLM_API_KEY` in root `.env` (API-key models) | Secret Manager mount (`make push-secrets`) |
| Vertex | ADC / no key | Cloud Run runtime SA |
| Firestore | `gcloud auth application-default login` (or SA JSON path) | Runtime SA from Terraform — **no JSON file** |
