#!/usr/bin/env bash
# Create the versioned GCS bucket used by Terraform remote state.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_load_root_env.sh"

ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
TF_DIR="${ROOT_DIR}/infra/terraform/gcp/envs/dev"
PROJECT_ID="${GCP_PROJECT_ID:?Set GCP_PROJECT_ID in root .env}"
REGION="${GCP_REGION:-asia-south1}"
BUCKET="${PROJECT_ID}-tfstate"
BACKEND_CONFIG="${TF_DIR}/backend.hcl"

if ! command -v gcloud >/dev/null 2>&1; then
  echo "gcloud CLI is required" >&2
  exit 1
fi

describe_error="$(mktemp "${TMPDIR:-/tmp}/tfstate-bucket.XXXXXX")"
trap 'rm -f "${describe_error}"' EXIT

if gcloud storage buckets describe "gs://${BUCKET}" \
  --project="${PROJECT_ID}" >/dev/null 2>"${describe_error}"; then
  echo "==> Terraform state bucket already exists: gs://${BUCKET}"
elif [[ "$(cat "${describe_error}")" == *"NOT_FOUND"* ]]; then
  echo "==> Creating Terraform state bucket: gs://${BUCKET}"
  gcloud storage buckets create "gs://${BUCKET}" \
    --project="${PROJECT_ID}" \
    --location="${REGION}" \
    --uniform-bucket-level-access
else
  echo "Unable to inspect gs://${BUCKET}:" >&2
  cat "${describe_error}" >&2
  exit 1
fi

gcloud storage buckets update "gs://${BUCKET}" \
  --project="${PROJECT_ID}" \
  --uniform-bucket-level-access \
  --versioning

if [[ ! -f "${BACKEND_CONFIG}" ]]; then
  cat >"${BACKEND_CONFIG}" <<EOF
bucket = "${BUCKET}"
prefix = "chatbot/dev"
EOF
  echo "==> Wrote ${BACKEND_CONFIG}"
else
  echo "==> Keeping existing ${BACKEND_CONFIG}"
fi

echo "Remote state is ready."
echo "Uncomment backend \"gcs\" {} in envs/dev/main.tf, then run make tf-init."
