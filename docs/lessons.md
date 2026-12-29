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

### 2026-08-16 — Knowledge upload NetworkError, doc stuck `uploading`
- **Symptom:** After `make deploy`, SPA upload showed `NetworkError when attempting to fetch resource.` The document listed as `uploading`.
- **Cause:** `POST /documents/uploads` (Cloud Run) succeeded, then the browser `PUT` to the GCS signed URL failed CORS. API CORS includes `CORS_ALLOWED_ORIGINS` (custom domain); the documents bucket CORS was only localhost + `{project}.web.app`.
- **Fix:** Pass `CORS_ALLOWED_ORIGINS` into Terraform as `cors_allowed_origins` and apply it on the documents bucket. Widen GCS `response_header` to `*`.
- **Avoid next time:** Signed PUT/GET is a second origin (`storage.googleapis.com`). Custom domains must be on **bucket CORS**, not only Cloud Run.

### 2026-08-16 — Firestore vector index 409, Terraform cannot import
- **Symptom:** `make tf-apply` failed with `Error 409: index already exists with index ID = CICAg…` on `google_firestore_index.rag_chunks_vector` (and the `document_id` composite). Import/Get/List for those IDs returned 404. Index LROs in `…/operations` were `SUCCESSFUL` / `READY`.
- **Cause:** Firestore created the collection-group vector indexes (768-d `embedding`, density `SPARSE_ALL`) but the Admin Get/List APIs do not return them. Terraform’s create therefore never lands in state; the next apply tries create again and 409s. Default create timeout is also shorter than some index builds.
- **Fix:** Drop `google_firestore_index` for these vector indexes. `scripts/ensure_firestore_vector_indexes.sh` creates them with gcloud and treats 409 / ALREADY_EXISTS as success. `make tf-apply` / `make deploy-backend` run it after apply.
- **Avoid next time:** Do not put Firestore vector indexes in Terraform until Get/List round-trips. After a 409, check `…/databases/(default)/operations` before assuming the index is missing.

### 2026-08-17 — Chat stream failed: missing COLLECTION vector index
- **Symptom:** SPA showed `Failed to stream chat reply` on a short message (`Hi`). Cloud Run: `FailedPrecondition: Missing vector index configuration` on `find_nearest`.
- **Cause:** Knowledge/RAG is on by default, so every chat embeds the query and searches `users/{uid}/rag_chunks`. That is a **COLLECTION** query. Indexes were created as **COLLECTION_GROUP**, which Firestore does not use for this `find_nearest`.
- **Fix:** Create COLLECTION-scope 768-d indexes (`embedding`, and `document_id` + `embedding`) via `ensure_firestore_vector_indexes.sh`. Retrieval exceptions fall back to ungrounded chat instead of failing the SSE stream.
- **Avoid next time:** Use the `query-scope` in Firestore’s error (`COLLECTION`). Do not assume collection-group vector indexes cover subcollection queries.

### 2026-08-17 — Document SSE kept Cloud Run from scaling to zero
- **Symptom:** Signed-in idle still billed API CPU; `/documents/events` never ended and an 8s `refetchInterval` woke the instance.
- **Cause:** Knowledge panel opened the SSE on mount for every logged-in session, plus a poll fallback whenever SSE dropped.
- **Fix:** One-shot `GET /documents`. Open SSE only when the library modal is open or a doc is in-progress/deleting; abort when all rows are `ready`/`failed` and the modal is closed. Remove the 8s poll.
- **Avoid next time:** An always-on SSE is a min-instance of 1. Chat SSE is per-turn; library watch must be gated the same way.

### 2026-08-17 — PDF figure citations sent `application/pdf` to Gemini
- **Symptom:** RAG figure crops (PNG) were attached as `data:application/pdf;base64,…`.
- **Cause:** Ingest stored `VectorRecord.mime_type` from the parent PDF. Chat prefers `hit.mime_type`. Layout Parser crops are PNG.
- **Fix:** Store the figure mime (`image/png` for crops; source mime for standalone images) on the vector row.
- **Avoid next time:** Parent document mime is not the crop mime.

### 2026-08-17 — `complete_upload` downloaded the PDF on the 512Mi API
- **Symptom:** Completing a large PDF could OOM or stall the public Cloud Run service.
- **Cause:** API `head()` then `download()` + SHA-256, even though the ingest worker (2Gi) hashes again.
- **Fix:** Complete only `head()`s for size/existence, re-checks quota, and enqueues. Worker verifies `checksum_sha256`.
- **Avoid next time:** Do not hash whole objects on the smallest Cloud Run service.

### 2026-08-17 — Document AI 429/5xx ACKed as permanent `parse_failed`
- **Symptom:** A Layout Parser 503 marked the doc failed; Pub/Sub did not retry.
- **Cause:** Every unexpected DocAI exception became `parse_failed` (permanent → worker 200 ACK).
- **Fix:** Map 429/5xx/deadline to `parse_unavailable` (transient). Keep `parse_failed` for corrupt/empty files.
- **Avoid next time:** ACK is HTTP 2xx. Retryable cloud errors must 500.

### 2026-08-17 — User quota trusted the claimed upload size
- **Symptom:** Claim 1KiB, PUT 100MB — complete updated `size_bytes` from GCS but never re-checked `max_user_bytes`.
- **Cause:** Signed PUT had no `x-goog-content-length-range`; quota ran only in `start_upload` against `request.size_bytes`.
- **Fix:** Bound the signed PUT and re-check `head.size` vs per-file and user caps on complete.
- **Avoid next time:** Client-claimed size is not the stored size.

### 2026-08-17 — Textbook PDFs failed with `too_many_pages`
- **Symptom:** Uploading Hoffman & Kunze and Kreyszig together both landed in `failed` with `too_many_pages`. Multi-file upload was unrelated.
- **Cause:** Layout Parser rejected any PDF over `max_pdf_total_pages` (150) before slicing. Those textbooks are hundreds of pages. The 15-page/20 MB split is the Document AI **online** cap, not a whole-document reject.
- **Fix:** Truncate to the first `max_pdf_total_pages` (now 400) and keep ingesting; stop earlier at `max_chunks_per_doc`. Show a human-readable error in the library if ingest still fails.
- **Avoid next time:** Do not fail the whole file when page count exceeds the timeout budget — index a prefix. Multi-upload does not share a page quota.

### 2026-08-22 — Ingest Cloud Run concurrency set to 1
- **Symptom:** Default Cloud Run concurrency is 80. A 2 GiB ingest instance holding a 100 MiB PDF plus chunks/figures/embeddings cannot safely run dozens of those at once.
- **Cause:** `google_cloud_run_v2_service` left `max_instance_request_concurrency` unset.
- **Fix:** Module exposes the knob; ingest is pinned to **1**. Peak RSS for one large PDF plus parse/embed stays under 2 GiB at that concurrency.
- **Avoid next time:** Measure peak RSS before raising ingest concurrency. Do not inherit the platform default of 80.

### 2026-08-22 — Firestore `in` filter silently dropped RAG scope past 30 docs
- **Symptom:** Selecting more than 30 documents returned hits from only the first 30 ids.
- **Cause:** Firestore `in` is capped at 30; the adapter sliced `document_ids[:30]`.
- **Fix:** Fan out `ceil(n/30)` `find_nearest` calls and merge by cosine similarity.
- **Avoid next time:** Provider filter limits are not the product's document cap. Paginate or fan out.

### 2026-09-16 — pnpm 12 rejected a placeholder build policy
- **Symptom:** `pnpm install --frozen-lockfile` failed with `ERR_PNPM_IGNORED_BUILDS` for esbuild.
- **Cause:** `frontend/pnpm-workspace.yaml` contained the literal placeholder `esbuild: set this to true or false`, while CI used a different pnpm major.
- **Fix:** Set `allowBuilds.esbuild: true`, pin pnpm 12.4.1 in the frontend and CI, and refresh the frontend lockfile.
- **Avoid next time:** Commit real boolean build-policy values and keep local/CI package-manager versions identical.

### 2026-09-16 — advertised HEIC uploads had no production decoder
- **Symptom:** Decoder validation showed Pillow could open AVIF/WebP but registered no HEIC/HEIF codec.
- **Cause:** The allowlists advertised formats based on filename and magic bytes without verifying runtime codec support.
- **Fix:** Remove HEIC/HEIF from API and browser allowlists; decoder-validate JPEG/PNG/WebP/AVIF before embedding.
- **Avoid next time:** Do not advertise an upload format until the exact container runtime successfully decodes a real sample.

### 2026-09-16 — emulator integration prerequisites were incomplete
- **Symptom:** The Firestore emulator stopped immediately because Java was absent; the Auth emulator account-update shortcut also did not mark email verified.
- **Cause:** Firestore's emulator is Java-based, and public Auth update APIs cannot grant privileged verification state.
- **Fix:** CI installs Temurin 21. The browser test explicitly recognizes the Auth emulator and bypasses only the production email-verification screen; production behavior is unchanged.
- **Avoid next time:** Provision Java before Firestore emulator tests and keep emulator-only authentication shortcuts behind build-time emulator configuration.

### 2026-09-16 — Homebrew retained a broken gcloud cask receipt
- **Symptom:** Old terminal history contained successful `gcloud` commands and account configuration remained, but `gcloud` was no longer on disk.
- **Cause:** Homebrew knew the `gcloud-cli` cask while `/opt/homebrew/Caskroom/gcloud-cli` was missing.
- **Fix:** `brew reinstall --cask gcloud-cli` restored and linked gcloud 585.0.0 without changing the active account/project.
- **Avoid next time:** Verify `gcloud --version`, account, and project before deployment; a saved config is not proof that the CLI payload exists.

### 2026-09-16 — Cloud Build could upload source but its runtime could not read it
- **Symptom:** `gcloud builds submit` uploaded the backend archive, then failed with `403 storage.objects.get` for the default Compute service account.
- **Cause:** Artifact Registry writer access covered the image destination, but the build runtime lacked read access to the implicit `_cloudbuild` source bucket.
- **Fix:** Terraform now owns a dedicated private seven-day source bucket and grants only its object-viewer role to the Compute build identity; deploys pass that bucket explicitly.
- **Avoid next time:** Cloud Build needs separate least-privilege access to both the source archive bucket and the Artifact Registry destination.

### 2026-09-27 — Signed-in chats returned 401 after Firebase revocation checks
- **Symptom:** The deployed SPA could reach Cloud Run and `/health` returned 200, but `/sessions` and `/chat/stream` returned 401 `Invalid or expired token`; the sidebar showed no previous chats. Firestore session documents still existed.
- **Cause:** `verify_id_token(check_revoked=True)` fetches the Firebase user record to check disabled/revoked status. The API runtime service account had Firestore/Vertex roles but lacked `firebaseauth.users.get`; the auth dependency mapped that permission failure to a generic 401.
- **Fix:** Grant the API runtime service account `roles/firebaseauth.viewer` in Terraform.
- **Avoid next time:** When enabling Firebase revocation checks, grant the API runtime identity Firebase Authentication read access and smoke-test an authenticated `/sessions` request.

### 2026-09-27 — Knowledge deletions failed on an unsupported Cloud Storage argument
- **Symptom:** Three document rows became `delete_failed`, and the ingest worker returned repeated HTTP 500 responses that triggered the Cloud Run 5xx alert. Pub/Sub retried the delete jobs while the documents stayed tombstoned in Firestore.
- **Cause:** `GcsBlobStore.delete_prefix()` passed `ignore_not_found=True` to `google.cloud.storage.Blob.delete()`. The deployed Cloud Storage Python client does not support that argument, so every object delete raised `TypeError` before metadata and quota cleanup.
- **Fix:** Call `Blob.delete(if_generation_match=...)` and catch `NotFound` explicitly for idempotent retries. The exact-path `delete()` method used the same unsupported argument and was fixed too. A regression test exercises both paths with the installed client signature.
- **Avoid next time:** Check the installed SDK method signature when adding a cloud API argument, and test cleanup paths with a strict fake that rejects unknown keywords.

### 2026-09-27 — Cloud Build staging bucket existed in state but not in GCS
- **Symptom:** The dedicated build source bucket returned 404 while preparing the live deletion hotfix, although Terraform still had the bucket and reader binding in state.
- **Cause:** The bucket had been deleted outside Terraform after its last apply; state alone did not prove the resource remained live.
- **Fix:** A targeted Terraform refresh and apply recreated only the private source bucket and its object-viewer binding for the Cloud Build runtime. The hotfix build then completed.
- **Avoid next time:** Describe the source bucket before Cloud Build; restore a missing bucket through Terraform instead of treating stale state as a successful preflight.


### 2026-10-02 — Duplicate lookup accidentally claimed upload cleanup ownership
- **Symptom:** A regression reproduced a failed lookup after `already_indexed=true` registering the existing document as the current upload.
- **Cause:** `onStarted` ran before the duplicate branch resolved; the upload hook used that ID for cancellation/error deletion.
- **Fix:** Resolve duplicates before registering optimistic state/cleanup ownership. Capture initiating user/session generation and ignore stale callbacks.
- **Avoid next time:** Only newly created uploads belong to client cleanup; signed-out abandoned uploads are reconciled on the server.

### 2026-10-02 — Transient ingestion lacked a durable bounded retry path
- **Symptom:** Review/regression tests found partial generations could remain queryable and failed operations had no fresh manual processing budget.
- **Cause:** Failure handling cleared pending operation state, retrieval selected vectors without generation restrictions, and job IDs were reused across operations.
- **Fix:** Preserve transient pending state for five processing attempts; persist terminal failure/cleanup before ACK; allocate unique operations/jobs and monotonic generations; filter nearest-neighbor queries before ranking; retain source and unblock Retry only after exact-generation cleanup.
- **Avoid next time:** Test partial writes, fifth-attempt crashes and cleanup outages together with retrieval exclusion. Retirement failures after a successful switch remain cleanup work on a Ready document.

### 2026-10-02 — Firebase refresh and automatic scrolling could outlive intended login activity
- **Symptom:** The owner reported week-long logins. Browser lifecycle review also found chat-generated scroll events would be counted by a broad scroll listener.
- **Cause:** Firebase refresh maintains identity; it does not impose the app's inactivity window. Browser scroll events are also emitted by programmatic auto-scroll.
- **Fix:** Add durable server sessions, one-hour idle/24-hour authentication-age limits, explicit activity notifications, cross-tab coordination and session-generation response guards. Use wheel/key/pointer/touch input for intentional scrolling; validate restoration/resume without recording activity.
- **Avoid next time:** Exercise inactivity while streaming/polling and verify both the API and UI expire despite a valid refreshed Firebase token.

### 2026-10-02 — New Retry/conflict codes were normalized to the wrong HTTP response
- **Symptom:** A direct route-mapping check showed newly added conflict/eligibility errors would lose their intended 409 behavior.
- **Cause:** The shared client-safe error allowlist did not contain the new document codes, so they normalized to `parse_failed`.
- **Fix:** Add explicit safe codes and regression assertions for Retry eligibility, cleanup conflicts and required backend status mapping. Unknown provider errors use transient processing policy; corrupt file decode failures are explicitly permanent.
- **Avoid next time:** Verify both typed errors and their API status mapping when adding recovery endpoints.


### 2026-10-02 — Static checks caught a fake-only Vertex coverage gap
- **Symptom:** The CI undefined-name check found `record` referenced inside the real SDK neighbor-response wrapper, although injected Vertex-client tests passed.
- **Cause:** Generation metadata had been added to the response wrapper, which has only SDK neighbor IDs/distances and no upload record.
- **Fix:** Return empty neighbor metadata and hydrate it through the existing Firestore sidecar. Add a fake-SDK regression for the actual wrapper while keeping Vertex undeployed.
- **Avoid next time:** Test cloud SDK response conversion as well as the higher-level injected adapter; run the CI undefined-name gate before release.

### 2026-10-02 — Morning API alert was a Cloud Run instance-availability failure
- **Symptom:** The owner received the `Chatbot Cloud Run 5xx responses` email at 09:49 IST. The failed request was `OPTIONS /sessions` at 09:44:54 IST on revision `gcp-chatbot-api-00022-wzw`.
- **Confirmed cause:** Cloud Run's request log reported `The request was aborted because there was no available instance.` Three autoscaling instance starts followed at the same time; startup probes succeeded about 20 seconds later. The session preflight and subsequent session reads then returned 200. The read-only query found one API 5xx since midnight UTC through the investigation; no application exception explains this request.
- **Uncertainty:** A cold-start/capacity transition likely contributed, but these logs do not establish the exact autoscaler/platform reason for dropping this request. The live API permits zero minimum and three maximum instances.
- **Status / mitigation:** Record the incident without changing live capacity or suppressing the alert. For production, evaluate one warm API instance with explicit approval of its ongoing cost, and bounded retries for safe reads/network failures; do not blindly retry mutating or streaming requests. Neither mitigation is deployed or verified for this incident.
- **Avoid next time:** Correlate the request timestamp, platform message and startup logs before treating a 5xx alert as an application exception. This policy aligns request counts as a rate over 300 seconds, so `0.003333...` represents one request per five minutes, not an error percentage. `No severity` means the policy has no severity label.

### 2026-10-02 — Release tooling exposed an incompatible Firebase binary and malformed vector flags
- **Symptom:** The installed Firebase standalone CLI failed with `bad CPU type in executable`; vector-index preparation failed before reaching GCP with `Bad syntax for dict arg: [flat]`.
- **Cause:** Firebase was an Intel-only executable on this Apple Silicon Mac. The index script used an invalid nested shorthand and the CLI split vector configuration at commas.
- **Fix:** Use the Node Firebase CLI from a temporary pnpm tool environment, leaving project dependencies unchanged. Pass vector configuration as JSON with an explicit alternative field separator. Deployment uses local Docker after the owner started it; the earlier Cloud Build job was cancelled.
- **Avoid next time:** Verify deployment tool versions/architecture and run the actual index command before switching a release; quoted shell text alone does not prevent the CLI's own dictionary parser from splitting nested values.

### 2026-10-02 — Terraform preparation correctly blocked an overlapping release plan
- **Symptom:** Creating the final release plan during the Firestore preparation apply failed to acquire the local state lock.
- **Cause:** Both operations use the same state; the TTL/index preparation apply was still waiting for GCP.
- **Fix:** Let the preparation apply finish and rerun the release plan against its completed state. Keep the lock enabled.
- **Avoid next time:** Serialize Terraform state operations even when other independent release checks run concurrently; never disable locking to bypass an active apply.

### 2026-10-02 — Browser warning test was dismissed by the activity it generated
- **Symptom:** Live browser automation found the idle warning, then timed out clicking `Stay signed in` because the button disappeared during pointer movement.
- **Cause:** Trusted pointer movement is accepted activity; moving to the button correctly renewed inactivity and dismissed the warning before the automation completed its click.
- **Fix:** Verify the warning action callback without an intermediate pointer move, and separately verify actual input/cross-tab lifecycle behavior. The rerun passed; no production UI change was needed.
- **Avoid next time:** Account for activity-driven warning dismissal in browser tests; a disappearing warning after real interaction is not evidence that the session failed to renew.

### 2026-10-02 — Multi-chunk PDF ingestion failed at Gemini embedding cardinality
- **Symptom:** Two production PDFs repeatedly failed at the embedding step with `RuntimeError: embedding count 1 != 16`; one appeared stuck parsing as each redelivery reparsed it.
- **Cause:** LiteLLM's Gemini Embedding 2 `embedContent` route treats multiple input strings/images as parts of one content and returns one combined vector. The adapter assumed one vector per input. The earlier release smoke used a single-chunk text file and missed this provider behavior.
- **Fix:** Send one chunk or figure per request, bound concurrent calls with the existing semaphore, preserve ordered results, and cancel unfinished siblings on failure/cancellation. Keep strict response validation. Six regressions cover multi-group ordering, concurrency, image inputs, query behavior, malformed vectors and cancellation. A real Vertex/Gemini check returned 18 distinct text embeddings, two distinct image embeddings and a query embedding, all 768-dimensional.
- **Avoid next time:** Include multi-chunk PDFs and multiple figures in production RAG smoke coverage; a single-input embedding check does not verify provider batch semantics. Recover exhausted documents through the existing fresh Retry operation after deploying the fix; do not reset counters or delete retained sources.

### 2026-10-02 — Image-only hotfix temporarily replaced worker service-agent IAM
- **Symptom:** The embedding hotfix plan unexpectedly contained seven IAM replacements in addition to three Cloud Run image updates. Worker logs recorded temporary unauthenticated 403 deliveries during the rollout; permissions were recreated and processing subsequently succeeded.
- **Cause:** Pub/Sub/Scheduler modules explicitly depend on Cloud Run. Their internal project-number data sources were deferred until apply when the image changed, making otherwise stable IAM member strings unknown and forcing replacements.
- **Fix:** Pass the project number from the existing root data source into these modules. A real dry-run plan using the previous image to simulate another image change contained exactly three in-place Cloud Run updates and zero IAM replacements. This plan was not applied; the embedding hotfix remains live.
- **Avoid next time:** Resolve stable identity inputs outside modules with broad service dependencies and inspect image-only plans for unrelated deletion/replacement. Keep workers private while retryable push deliveries recover.

### 2026-10-02 — Owner changed document processing to manual Retry only
- **Symptom:** The embedding incident repeatedly reparsed failed documents under the five-attempt policy. The owner requested one processing attempt and explicit manual Retry instead.
- **Change:** Ingest/reindex now terminalize a failed first attempt, preserve the source and durable cleanup, and acknowledge after failure is saved. Manual Retry allocates a new operation/generation with one attempt. Crash redelivery finalizes failure without processing again; cancellation attempts to save failure while fenced ownership is still held. Remove document embedding retry loops and disable LiteLLM/Document AI processing retries. Query embedding retry behavior remains separate from document ingestion.
- **Verification:** Regressions cover first-failure eligibility, permanent failures, manual operation budgets, duplicate delivery, an interrupted first attempt, failed reindex cleanup and SDK retry disabling. Cleanup/reconciliation still recover durable work without restarting failed ingestion.
- **Avoid next time:** Distinguish transport delivery recovery from another processing run and audit provider retry loops when changing the operation policy. This entry supersedes the earlier five-attempt decision.

### 2026-10-02 — Operator fixture cannot sign browser upload URLs with user ADC
- **Symptom:** Local maintenance smoke setup failed in `generate_signed_url` because user ADC has an access token but no signing key/service-account identity. The failed upload metadata was rolled back by the document service; empty quota metadata remained.
- **Cause:** The fixture invoked the browser upload signing flow directly with operator user credentials. Production Cloud Run uses its service account and is unaffected.
- **Fix:** Prepare only an isolated test tenant's quota-backed document record/source with provider APIs, then use the real completion, queue, Retry and deletion services. Remove the unused quota record from the failed setup and all successful fixture data after verification.
- **Avoid next time:** Use the authenticated deployed API when testing signed browser URLs. Operator fixtures using user ADC should write their scoped test source directly; do not introduce service-account key files to make the fixture sign URLs.

### 2026-10-03 — Semantic splitting ignored topic changes in shorter documents
- **Symptom:** A regression with two distinct topics produced one semantic chunk when their combined text fit under the selected maximum size.
- **Cause:** The shared window splitter inspected boundaries only when another size-limited window was needed, treating size as a reason to suppress semantic boundaries.
- **Fix:** Semantic windows consider topic boundaries even in the final window; other strategies keep their normal size-based packing. Validate embedding cardinality and bound final window allocation at the indexed cap plus one.
- **Avoid next time:** Test semantic behavior independently of maximum size and test near-size overlap against long content. Chunk size is a ceiling, not a reason to ignore detected topic changes.

### 2026-10-03 — Expanded Knowledge settings clipped on short phone screens
- **Symptom:** The new settings form exceeded the 85vh modal on a 360×640 viewport. Browser automation could scroll the overflow-hidden container programmatically, while ordinary users had no scrolling affordance.
- **Cause:** The library modal assumed only its document list needed to scroll; expanded controls added height outside that list.
- **Fix:** Allow the dialog itself to scroll vertically and preserve section sizes. Verified desktop, 390×844 and 360×640 layouts, editable inputs and Save in a real browser.
- **Avoid next time:** Inspect small-screen screenshots as well as browser visibility assertions; programmatic scrolling can hide clipping defects.

### 2026-10-03 — Hosting rollback identifier lookup required a quota project
- **Symptom:** Reading Hosting release identifiers with a raw Google REST request returned 403 despite a valid operator access token.
- **Cause:** The user credential's request had no quota project and the API selected an unrelated default consumer project.
- **Fix:** Send `x-goog-user-project: spring-iris-503817-c0` on the operator request, then confirm the saved response contains a release rather than an error object. No application credential or IAM change was needed.
- **Avoid next time:** Use `curl --fail` for release preparation requests and supply the verified quota project for Google APIs that require it.

### 2026-10-03 — Large chunks understated indexed page coverage
- **Symptom:** A cached document rechunked into one large chunk reported only its first page as indexed, although the chunk retained content from several parsed pages.
- **Cause:** Indexed page count was derived from chunk citation start pages; those identify citation locations, not total covered pages.
- **Fix:** Preserve the parser's indexed page count when the chunk cap does not truncate content. Keep capped-generation reporting based on retained chunks. Added a regression for one chunk spanning three pages.
- **Avoid next time:** Separate citation start pages from coverage counts when changing chunk boundaries.

### 2026-10-03 — Session activity capture restored controlled inputs before React read them
- **Symptom:** The hosted settings form kept numeric fields at their saved values even after trusted keyboard typing; the selected strategy changed, but size/overlap submitted their old values. The standalone modal preview and synthetic change-event tests had passed.
- **Cause:** The global session activity listener ran in event capture and synchronously published auth state. That rerender restored controlled inputs before their React change handlers received the event. Event tracing showed the old numeric value already present during document capture.
- **Fix:** Defer trusted activity to a coalesced next task after event dispatch, guarded by session generation and disposal; a microtask still ran between native listeners in the authenticated browser. Preserve unsaved settings drafts across server refreshes and initialize controls before enabling editing. Added activity ordering/stale-generation and draft-preservation regressions; validate with real authenticated browser typing rather than only standalone previews.
- **Avoid next time:** Exercise editable controls with the real auth activity listener attached; a synthetic event is untrusted and bypasses this capture path.
