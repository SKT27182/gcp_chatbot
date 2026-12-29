#!/usr/bin/env bash
# Build the API image, then terraform apply (image + app env from root .env).
# BUILD=local (default): docker buildx --push from this machine.
# BUILD=gcp: Cloud Build in GCP (uploads backend/ only, minus .gcloudignore).
# Same image is used for API + worker Cloud Run services (different CMD in TF).
# App knobs → Cloud Run via Terraform additional_env_vars.
# Gemini key (gemini/* only) comes from Secret Manager via make push-secrets.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_load_root_env.sh"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_tf_common.sh"

ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
TF_DIR="$(tf_dir)"

PROJECT_ID="${GCP_PROJECT_ID:?Set GCP_PROJECT_ID in root .env}"
REGION="${GCP_REGION:-asia-south1}"
REPO="gcp-chatbot"
SERVICE="gcp-chatbot-api"
WORKER_SERVICE="gcp-chatbot-worker"
IMAGE_TAG="${IMAGE_TAG:-$(git -C "${ROOT_DIR}" rev-parse --short HEAD 2>/dev/null || echo latest)}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/api:${IMAGE_TAG}-amd64"
BUILD="${BUILD:-local}"
CLOUD_BUILD_SOURCE_BUCKET="${PROJECT_ID}-chatbot-cloudbuild-source"

if [[ "${BUILD}" != "local" && "${BUILD}" != "gcp" ]]; then
  echo "BUILD must be local or gcp (got: ${BUILD})"
  echo "  make deploy-backend                 # local docker push (default)"
  echo "  make deploy-backend BUILD=gcp       # Cloud Build in GCP"
  exit 1
fi

if ! command -v gcloud >/dev/null 2>&1; then
  echo "gcloud CLI required. See docs/deploy.md"
  exit 1
fi
if ! command -v terraform >/dev/null 2>&1; then
  echo "terraform CLI required for deploy-backend"
  exit 1
fi

if [[ -f "${TF_DIR}/backend.hcl" ]]; then
  echo "This project uses local Terraform state; remove stale ${TF_DIR}/backend.hcl." >&2
  exit 1
fi
validate_local_tfstate_project "${PROJECT_ID}"
echo "==> Terraform preflight"
terraform -chdir="${TF_DIR}" init -input=false
terraform -chdir="${TF_DIR}" validate

# App knobs from root .env. JOBS_ENABLED / PUBSUB_TOPIC / JOB_LEASE_SECONDS
# are Terraform-owned on Cloud Run — local .env must not override them.
additional_env_vars="$(build_additional_env_vars)"
cors_allowed_origins="${CORS_ALLOWED_ORIGINS:-${CORS_ORIGINS:-}}"

if [[ "${BUILD}" == "gcp" ]]; then
  if ! gcloud storage buckets describe \
    "gs://${CLOUD_BUILD_SOURCE_BUCKET}" \
    --project="${PROJECT_ID}" >/dev/null 2>&1; then
    echo "Cloud Build source bucket is missing." >&2
    echo "Run make tf-apply once to create least-privilege Cloud Build staging, then retry." >&2
    exit 1
  fi
  # Uploads backend/ source (not the monorepo). .gcloudignore skips .venv/tests/.env.
  echo "==> Cloud Build (in GCP) → ${IMAGE}"
  echo "    Uploads backend/ only (minus .gcloudignore). If this fails on API/IAM, run: make tf-bootstrap"
  gcloud builds submit \
    --project="${PROJECT_ID}" \
    --tag "${IMAGE}" \
    --timeout=1200s \
    --machine-type=e2-highcpu-8 \
    --gcs-source-staging-dir="gs://${CLOUD_BUILD_SOURCE_BUCKET}/source" \
    --quiet \
    "${ROOT_DIR}/backend"
else
  if ! command -v docker >/dev/null 2>&1; then
    echo "docker CLI required for BUILD=local. Install Docker, or: make deploy-backend BUILD=gcp"
    exit 1
  fi
  echo "==> Configuring Docker auth for Artifact Registry"
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
  echo "==> Building + pushing image: ${IMAGE} (linux/amd64, no attestations)"
  docker buildx build \
    --platform linux/amd64 \
    --provenance=false \
    --sbom=false \
    -t "${IMAGE}" \
    --push \
    "${ROOT_DIR}/backend"
fi

# Cloud Run keys on the image string. Reusing :{gitsha}-amd64 after a rebuild
# does not create a revision, so uncommitted (or same-SHA) pushes never go live.
echo "==> Resolving image digest for Cloud Run"
DIGEST="$(gcloud artifacts docker images describe "${IMAGE}" --format='value(image_summary.digest)')"
if [[ -z "${DIGEST}" ]]; then
  echo "Failed to resolve digest for ${IMAGE}"
  exit 1
fi
IMAGE_PIN="${IMAGE%:*}@${DIGEST}"
echo "==> Cloud Run image: ${IMAGE_PIN}"

echo "==> Applying Terraform (API + worker image + additional_env_vars from .env)"
backup_local_tfstate
if [[ "${TF_AUTO_APPROVE:-0}" == "1" ]]; then
  terraform -chdir="${TF_DIR}" apply \
    -var="project_id=${PROJECT_ID}" \
    -var="region=${REGION}" \
    -var="cloud_run_image=${IMAGE_PIN}" \
    -var="additional_env_vars=${additional_env_vars}" \
    -var="cors_allowed_origins=${cors_allowed_origins}" \
    -auto-approve
else
  TF_PLAN="${TF_DIR}/tfplan"
  trap 'rm -f "${TF_PLAN}"' EXIT
  terraform -chdir="${TF_DIR}" plan \
    -var="project_id=${PROJECT_ID}" \
    -var="region=${REGION}" \
    -var="cloud_run_image=${IMAGE_PIN}" \
    -var="additional_env_vars=${additional_env_vars}" \
    -var="cors_allowed_origins=${cors_allowed_origins}" \
    -out=tfplan
  terraform -chdir="${TF_DIR}" apply tfplan
  rm -f "${TF_PLAN}"
  trap - EXIT
fi

ensure_firestore_vector_indexes "${PROJECT_ID}"

URL="$(gcloud run services describe "${SERVICE}" --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)')"
WORKER_URL="$(gcloud run services describe "${WORKER_SERVICE}" --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)' 2>/dev/null || true)"
echo "==> Deployed API: ${URL}"
if [[ -n "${WORKER_URL}" ]]; then
  echo "==> Deployed worker: ${WORKER_URL}"
fi
echo "Add to frontend/.env:  VITE_API_BASE_URL=${URL}"
echo "Then: make deploy-frontend"
