# Lessons (battle-tested)

Living log of **real** failures, cost surprises, and IAM/CORS mistakes.  
**Agents and humans must append here** whenever something breaks during local cloud use or deploy (same PR/change when possible). See `AGENTS.md`.

Format for each entry:

```markdown
### YYYY-MM-DD — short title
- **Symptom:** …
- **Cause:** …
- **Fix:** …
- **Avoid next time:** …
```

---

## Known gotchas (starter set)

### CORS allowlist

Localhost + `https://{GCP_PROJECT_ID}.web.app` are automatic. Optional extras: `CORS_ALLOWED_ORIGINS=https://custom.example.com` (comma-separated, no trailing slash).

### Browser CORS error but curl works

CORS is a browser rule. Confirm `GCP_PROJECT_ID` is set on Cloud Run (Terraform sets it). For a custom domain, set `CORS_ALLOWED_ORIGINS` and redeploy. No trailing slash on origins.

### UI fails after Hosting deploy; API URL “wrong”

`VITE_API_BASE_URL` is baked at **build** time from `frontend/.env`. Rebuild frontend after Cloud Run URL changes (`make show-outputs` → update `frontend/.env` → `make deploy-frontend`).

### Make vs gcloud vs root `.env`

- FastAPI + Make + scripts → **root `.env`**
- `gcloud config set project` alone does not feed Make unless `.env` is missing and the Makefile falls back to gcloud
- Put `GCP_PROJECT_ID` in root `.env`

### Vertex / LiteLLM permission denied

- Local: `gcloud auth application-default login`
- Cloud Run: runtime SA needs `roles/aiplatform.user`
- Check `GCP_PROJECT_ID`, `GCP_LOCATION`, `LITELLM_MODEL`

### Firestore permission denied

Runtime SA needs `roles/datastore.user`. Database must exist (Native) in the expected location.

### TypeScript 6 `baseUrl` deprecation

`frontend/tsconfig.app.json` sets `"ignoreDeprecations": "6.0"`.

### Missing LITELLM_API_KEY / Firestore credentials
- **Symptom:** Local `gemini/*` fails without a key; Vertex fails without ADC/project.
- **Fix:** For `gemini/*` set `LITELLM_API_KEY`. For `vertex_ai/*` use ADC + `GCP_PROJECT_ID` (no API key). Firestore: ADC or SA JSON.

### Cost

Vertex / Gemini tokens are the main Phase-1 bill. Set a budget alert early; prefer Flash + short history.

Filter infra by Billing labels `app=chatbot` / `env=dev` (Terraform). Token attribution needs `vertex_ai/*` + request `labels` — AI Studio API keys are not label-filterable in GCP Billing.

### Firestore has no simple `labels` in Terraform

`google_firestore_database` only supports Resource Manager `tags` (`tagKeys/…`), not `labels={env=…}`. Don’t pass `labels` or apply will fail.

---

## Deploy diary

<!-- Append new dated entries below as you learn them in production. -->

### 2026-07-28 — Chat 500: Vertex model not found (gemini-2.0-flash)
- **Symptom:** UI `{"detail":"Failed to generate chat reply"}`; logs `Publisher model …/gemini-2.0-flash was not found` (404).
- **Cause:** Gemini 2.0 Flash retired (June 2026); also avoid bare ids that 404 in some regions.
- **Fix:** `LITELLM_MODEL=vertex_ai/gemini-2.5-flash` (works in `asia-south1`). Redeploy Cloud Run env (`make deploy-backend` or tf-apply with updated tfvars).
- **Avoid next time:** Prefer current Gemini Flash IDs from Vertex model docs; smoke-test `generateContent` before shipping.
- **Symptom:** Firebase ACTIVE in Console/`projects:list`, but `make deploy-frontend` still runs `addfirebase`, fails, then says project “not visible”.
- **Cause:** Script grepped CLI table output unreliably; `addfirebase` on an already-linked project errors and the same bad check failed again.
- **Fix:** Detect via `GET https://firebase.googleapis.com/v1beta1/projects/{id}` (state=ACTIVE); skip addfirebase when already linked.
- **Avoid next time:** Don’t scrape `firebase projects:list` tables for automation.
- **Symptom:** `Container manifest type 'application/vnd.oci.image.index.v1+json' must support amd64/linux`
- **Cause:** (1) arm64 default on Apple Silicon; (2) BuildKit provenance/SBOM turns the push into an OCI index Cloud Run mishandles.
- **Fix:** `docker buildx build --platform linux/amd64 --provenance=false --sbom=false --push`, tag `…-amd64`.
- **Avoid next time:** Never push default Mac/OrbStack builds to Cloud Run as-is. Local deploy uses `docker buildx --platform linux/amd64 --provenance=false --sbom=false`. Use `make deploy-backend BUILD=gcp` when you want linux/amd64 built in GCP.

### 2026-07-28 — Cloud Run traffic type enum rejected
- **Symptom:** `terraform apply` failed: `expected traffic.0.type to be one of ["TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST" "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION" ""], got TRAFFIC_TARGET_ALLOCATION_TYPE_PERCENT`
- **Cause:** Invalid `traffic.type` in `modules/cloud_run` — percent is a separate field, not the type enum.
- **Fix:** Use `type = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"` with `percent = 100`.
- **Avoid next time:** Copy traffic blocks from current HashiCorp `google_cloud_run_v2_service` docs.

### 2026-07-28 — Cloud Resource Manager API disabled after user_project_override
- **Symptom:** `tf-apply` refresh fails: `Cloud Resource Manager API has not been used … or it is disabled` on every `google_project_service`.
- **Cause:** Provider `user_project_override` / `billing_project` routes quota through the project; that requires `cloudresourcemanager.googleapis.com` (and usually `serviceusage.googleapis.com`).
- **Fix (then):** `gcloud services enable cloudresourcemanager.googleapis.com serviceusage.googleapis.com --project=…` then `make tf-apply`.
- **Avoid next time:** Don’t use `user_project_override` unless Terraform manages Firebase; prefer Firebase CLI.
- **Symptom:** Infra mostly created, then `Error creating Project: googleapi: Error 403: The caller does not have permission` on `module.firebase_hosting.google_firebase_project`.
- **Cause:** Firebase Management API often rejects end-user ADC from `gcloud auth application-default login`.
- **Fix:** Use `make ensure-firebase` / `make deploy-frontend` (Firebase CLI). Do not manage Firebase via Terraform with user ADC.
- **Avoid next time:** Firebase Hosting = CLI only.

### 2026-07-28 — Dropped bootstrap + TF Firebase; APIs via Terraform only
- **Symptom:** Duplicate API enablement (`bootstrap_gcp.sh` + `google_project_service`) and unused `user_project_override` after Firebase moved to CLI.
- **Cause:** Override flags were for Terraform Firebase; bootstrap was the chicken-and-egg unlock for those flags.
- **Fix:** Removed `scripts/bootstrap_gcp.sh`, `make bootstrap-gcp`, provider override/billing_project, and `modules/firebase_hosting`. APIs stay in Terraform `local.apis`; Hosting stays `ensure-firebase` / `deploy-frontend`.
- **Avoid next time:** Plain `provider "google"` + TF API enablement; Firebase CLI for Hosting.

### 2026-07-28 — Slimmed root .env; app env via additional_env_vars
- **Symptom:** Root `.env` and `terraform.tfvars` both carried model/CORS/repo/service names.
- **Cause:** App knobs were duplicated into Terraform variables and overridden on every deploy.
- **Fix:** Dropped `ARTIFACT_REPO` / `CLOUD_RUN_SERVICE` from `.env`. Slimmed `terraform.tfvars` to `project_id` / `region` / `environment`. App env stays in `.env` and is passed as `additional_env_vars` on `make deploy-backend`.
- **Avoid next time:** App config in `.env`, infra in tfvars; inject app env on deploy — don’t duplicate knobs in both.

### 2026-07-28 — Auto CORS from GCP project id
- **Symptom:** Had to list every Hosting URL in `CORS_ORIGINS` after each deploy.
- **Cause:** CORS was a manual allowlist only.
- **Fix:** API always allows localhost + `https://{GCP_PROJECT_ID}.web.app` / `.firebaseapp.com`; optional `CORS_ALLOWED_ORIGINS` for custom domains.
- **Avoid next time:** Don’t require Hosting URLs in `.env` when project id is already known.

### 2026-07-28 — delete-project clears local Terraform state
- **Symptom:** After deleting a GCP project and creating a new one, `tf-apply` still targeted orphaned state for the old project id.
- **Cause:** `gcloud projects delete` does not remove local `terraform.tfstate`.
- **Fix:** `make delete-project CONFIRM=yes` now backs up/moves `terraform.tfstate` (+ `.firebaserc` if it matched) after scheduling project deletion.
- **Avoid next time:** Don’t manually `mv` state after delete-project — the script handles it.

### 2026-07-28 — FIRESTORE_DATABASE=(default) broken by bash + Cloud Run
- **Symptom:** Chat 500 `Failed to generate chat reply`; logs: `database default does not exist`.
- **Cause:** Unquoted `FIRESTORE_DATABASE=(default)` in `.env` is a bash array when sourced; deploy passed `default` and overwrote Terraform’s `(default)`.
- **Fix:** Quote as `FIRESTORE_DATABASE="(default)"`; stop injecting it via `additional_env_vars`; normalize `default` → `(default)` in Settings.
- **Avoid next time:** Never unquote parentheses in `.env` values that scripts `source`.

### 2026-07-30 — vite build Abort trap 134 (Homebrew Node + ada-url)
- **Symptom:** `make deploy-frontend` / `pnpm build` fails with `pointer being freed was not allocated` / `Abort trap: 6` / exit 134 during `vite build`.
- **Cause:** Homebrew `node` linked against `libada.3.dylib` while `ada-url` only shipped `libada.4`; a forced `libada.3 → libada.4` symlink was ABI-incompatible and crashed malloc.
- **Fix:** Remove the bad symlink; `brew reinstall node` (bottle `26.5.0_1` links `libada.4.dylib`).
- **Avoid next time:** Don’t symlink major dylib versions to “fix” Node; reinstall/upgrade the formula that owns the ABI.

### 2026-07-30 — Custom Domain (Cloudflare + Firebase Hosting) SSL verification
- **Symptom:** Firebase Hosting custom domain SSL provisioning stuck in "Pending" or failing.
- **Cause:** Cloudflare DNS proxy status set to Orange Cloud (Proxied) before ACME verification completed.
- **Fix:** Keep Cloudflare DNS Proxy status set to **DNS Only (Grey Cloud)** during domain verification and Let's Encrypt / GTS certificate issuance. Enable CORS (`CORS_ALLOWED_ORIGINS=https://gcpchatbot.skt27182.com`) and add domain to Firebase Auth Authorized Domains.
- **Avoid next time:** Always use Grey Cloud during Firebase Hosting SSL provisioning.

### 2026-08-15 — Cloud Run kept serving old image after deploy-backend
- **Symptom:** Frontend picker showed “Couldn't load models”; `GET /models` was `{"detail":"Not Found"}` while `/health` was 200. OpenAPI listed only the old routes.
- **Cause:** Image tag is `{gitsha}-amd64`. Uncommitted picker code was built and pushed to the **same** tag; Terraform saw no `cloud_run_image` change, so Cloud Run never created a new revision.
- **Fix:** `scripts/deploy_backend.sh` resolves the Artifact Registry digest after push and passes `image@sha256:…` to Terraform so every rebuild rolls API + worker.
- **Avoid next time:** Don’t assume overwriting a git-SHA tag updates Cloud Run; pin the digest (or change the tag) on every deploy.

### 2026-08-15 — Partner Vertex models: No module named 'vertexai'
- **Symptom:** Picker Gemini worked; Claude/Gemma/GPT-OSS/Grok/Qwen failed with `vertexai import failed … No module named 'vertexai'`.
- **Cause:** LiteLLM’s Gemini `vertex_ai/` path uses HTTP; partner/Model Garden models import the Vertex SDK (`vertexai` from `google-cloud-aiplatform`). The image only had Firestore/Pub/Sub Google clients.
- **Fix:** `uv add 'google-cloud-aiplatform>=1.38'` in `backend/` and redeploy the API image.
- **Avoid next time:** Treat `google-cloud-aiplatform` as required for any non-Gemini Vertex catalog model, not optional.

### 2026-08-15 — Dropped Claude/Grok from the picker
- **Symptom:** After partner SDK + region pins, Claude 404’d on `us-east5` (and previously 429’d on global quota). Grok 4.3 404’d on `us-central1`; Grok 4.6/4.20 429’d. GPT-OSS / Qwen / Gemma worked.
- **Cause:** Claude/Grok need Model Garden Enable + partner terms (not Terraform-completable) and often start with **zero quota**. Regional 404 means the project is not entitled in that location even if global Enable succeeded.
- **Fix:** Remove Claude and Grok from `VERTEX_MODELS`. Expand Gemini (`gemini-3.7-flash`, `gemini-3.6-flash`) and add open MaaS that shares working regions: Mistral / Codestral (`us-central1`), Llama 3.3 70B (`us-central1`), DeepSeek V3.2 (`global`).
- **Avoid next time:** Don’t put Claude/Grok (or other unpaid partner cards) in the picker until Enable + a successful predict are confirmed on this project.

### 2026-08-15 — Dropped Mistral from the picker
- **Symptom:** Mistral Medium 3, Small 3.1, and Codestral 2 were still in `GET /models` after Claude/Grok were removed.
- **Cause:** Same class as other unpaid partner cards: Model Garden Enable + quota are not guaranteed on this project.
- **Fix:** Remove the three Mistral/Codestral ids from `VERTEX_MODELS`. Keep GPT-OSS / Llama / DeepSeek / Qwen / Gemma.
- **Avoid next time:** Don’t catalogue Mistral until Enable + a successful predict are confirmed here.

### 2026-08-15 — Grok 404/400 on us-central1; Claude 429 on global quota
- **Symptom:** After partner SDK was installed, Qwen/Gemma/GPT-OSS worked. Grok 4.20 returned `only available via global endpoint` from `us-central1`. Grok 4.3 404’d `publishers/xai/models/grok-4.3` in `us-central1`. Grok 4.6 and Claude Haiku returned `429 RESOURCE_EXHAUSTED` (`global_online_prediction_requests_per_base_model` for Claude).
- **Cause:** Grok MaaS is **global-endpoint only**. The catalog had Grok 4.20 on `us-central1`, and LiteLLM’s Model Garden handler uses `vertex_location or "us-central1"` so a dropped/missing location still hits Iowa. Claude was correctly on `global`; that 429 is Vertex’s **global Claude quota** (often 0 until a quota increase), not a bad model id.
- **Fix:** Catalog all Grok ids as `global` and pin LiteLLM `api_base` to `https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/endpoints/openapi`. Route Claude to `us-east5` so it uses the regional quota metric. Enable each partner model in Model Garden; if 429 persists, request quota for that base model.
- **Avoid next time:** Don’t copy GPT-OSS’s `us-central1` onto Grok. Don’t treat a named `…_per_base_model` 429 as a routing bug until the URL location matches the model card. (Superseded the same day: Claude/Grok were removed from the picker — see the entry above.)

### 2026-08-15 — Worker Cloud Run failed to start on first tf-apply (uvicorn not in PATH)
- **Symptom:** `make tf-apply` failed on `module.cloud_run_worker`: container did not listen on `PORT=8080`. Logs: `error finding executable "uvicorn" in PATH [/usr/local/sbin … /bin]` on revision `gcp-chatbot-worker-00006-*`; container name `hello-1`.
- **Cause:** First apply uses Cloud Run’s hello placeholder (`us-docker.pkg.dev/cloudrun/container/hello`) so the service can exist before a real image is pushed. Terraform still set `command = ["uvicorn"]`. Cloud Run resolves `command` against a default PATH, not the image `PATH` (`/app/.venv/bin`). Hello has no uvicorn at all.
- **Fix:** Skip worker `command`/`args` while `cloud_run_image` is the hello placeholder. On a real image, start `/app/.venv/bin/uvicorn app.worker.main:app`. Then `make tf-bootstrap` (hello) followed by `make deploy-backend` (real image + worker entrypoint).
- **Avoid next time:** Don’t override Cloud Run `command` to a PATH binary like `uvicorn`. Don’t assume first apply already has the API image.

### 2026-08-15 — Bare tf-apply could replace a live image with hello
- **Symptom:** After `make deploy-backend` pinned an Artifact Registry digest, a later `make tf-apply` (no `-var cloud_run_image`) planned Cloud Run back to `us-docker.pkg.dev/cloudrun/container/hello` and emptied `additional_env_vars`.
- **Cause:** Terraform input variables are not remembered from state. `cloud_run_image` defaulted to hello and `additional_env_vars` defaulted to `{}`.
- **Fix:** Required variables (no hello/empty defaults). `make tf-bootstrap` is the only hello path (refuses if a real image is live). `make tf-apply` / `tf-plan` read the currently deployed API image and pass root `.env` app knobs. `JOBS_ENABLED` / `PUBSUB_TOPIC` / `JOB_LEASE_SECONDS` stay Terraform-owned and are not forwarded from `.env`.
- **Avoid next time:** Never give `cloud_run_image` a placeholder default. Don’t let local job flags overlay Cloud Run.

### 2026-08-15 — macOS Bash 3.2 crashes `tf.sh` when TF_FLAGS is empty
- **Symptom:** `make tf-plan` / `make tf-apply` (no extra flags) aborted immediately: `TF_FLAGS[@]: unbound variable`.
- **Cause:** macOS ships Bash 3.2. With `set -u`, `"${TF_FLAGS[@]}"` is an unbound expansion when the array is empty.
- **Fix:** Only expand the array when `${#TF_FLAGS[@]} -gt 0`; otherwise call `run_terraform` with no extra args.
- **Avoid next time:** Don’t pass `"${arr[@]}"` under `set -u` on Bash 3.2 unless the array is known non-empty.

### 2026-08-15 — gcloud describe failure treated as “service missing”
- **Symptom:** `gcloud run services describe` failing for auth/network looked like an empty image. Bootstrap / destroy pre-apply could then replace a **live** API with the hello placeholder.
- **Cause:** `current_cloud_run_image` used `2>/dev/null || true`. Any non-zero exit became “no service”.
- **Fix:** Capture stderr. Return 2 only for NOT_FOUND; any other describe failure is fatal. Bootstrap refuses hello unless the service is confirmed missing or already hello. Destroy skips the pre-apply on NOT_FOUND and refuses to apply hello when describe fails for other reasons.
- **Avoid next time:** Fail closed on Cloud Run describe. Never treat PERMISSION_DENIED / network errors as “create from hello”.

### 2026-08-15 — Permanent title failures burned the DLQ budget
- **Symptom:** A deleted session (or other non-retryable title error) returned HTTP 500. Pub/Sub retried until `max_delivery_attempts` and the message landed on the DLQ.
- **Cause:** `TitleJobProcessor` raised after `complete_job(failed)` for every exception, including `session_not_found`.
- **Fix:** Return `failed_permanent` (worker 200 ACK) after marking the job failed. Keep 500 only for transient LLM/Firestore errors. Raise `max_delivery_attempts` to 20.
- **Avoid next time:** ACK poison/permanent jobs. Don’t spend retry budget on work that cannot succeed.

### 2026-08-15 — Stranded queued title jobs never republished
- **Symptom:** If `create_job` succeeded and the process died before `publish`, later chat turns skipped the `queued` record. A republished `failed` job also stayed `failed` until the worker claimed it.
- **Cause:** Enqueue skipped `queued` to avoid duplicate publishes, and republish of `failed` did not change status.
- **Fix:** Skip only `running` / `succeeded`. Republish stranded `queued`. Call `requeue_job` (status back to `queued`, clear lease/error) before republishing `failed`.
- **Avoid next time:** Don’t treat `queued` as “already in flight” unless a publish is known to have succeeded.

### 2026-08-15 — Stale SSE callbacks after session switch / logout
- **Symptom:** Switching chats, logging out, or changing accounts while a reply was streaming let `onToken` / `onDone` / abort catch write into the newly loaded conversation.
- **Cause:** Only Stop/New chat aborted the fetch. Session select and UID change cleared Zustand state without invalidating in-flight handlers. Abort catch raced with `loadConversation`.
- **Fix:** Bump a stream generation, abort fetch + title poll, and no-op callbacks / abort catch when the generation no longer matches.
- **Avoid next time:** Treat session identity as part of stream ownership, not just the AbortController.

### 2026-08-15 — SSE parser dropped a trailing incomplete event
- **Symptom:** If the stream ended with a `data:` event that had no trailing `\n\n`, the last event (often `done`) was left in the buffer and never dispatched.
- **Cause:** The parser only flushed complete `\n\n`-delimited parts inside the read loop.
- **Fix:** After `done`, `decoder.decode()` the remainder and parse leftover buffer.
- **Avoid next time:** Always flush a streaming TextDecoder and the leftover SSE buffer at EOF.

### 2026-08-15 — Equal Pub/Sub timeout, ack, and lease
- **Symptom:** Worker timeout, push ack deadline, and job lease were all 120s, with only 5 delivery attempts. A slow title job could still be running when Pub/Sub retried and the lease expired.
- **Cause:** The three knobs were copied from the same number “to keep them in sync”.
- **Fix:** Worker timeout **90s** < ack **120s** < lease **180s**. `max_delivery_attempts` **20**.
- **Avoid next time:** Stagger request timeout, ack deadline, and lease so a retry cannot claim a still-running job.
