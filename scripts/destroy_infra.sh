#!/usr/bin/env bash
# Tear down Terraform-managed infra + disable Firebase Hosting (project kept).
# Run from repo root via: make tf-destroy
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_load_root_env.sh"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_tf_common.sh"

TF_DIR="$(tf_dir)"
PROJECT_ID="$(tf_require_project)"

if ! command -v terraform >/dev/null 2>&1; then
  echo "terraform CLI required"
  exit 1
fi

echo "==> Destroying Terraform resources in ${TF_DIR}"
echo "    project=${PROJECT_ID}"
echo "    This removes Cloud Run, Firestore, Artifact Registry, secrets, SA IAM, etc."
echo ""

# Cloud Run may have deletion_protection=true from earlier applies — clear it first.
# Pass the live image so this apply cannot replace a running service with hello.
# Auth/network describe failures are fatal; only a confirmed NOT_FOUND skips apply.
echo "==> Ensuring Cloud Run deletion_protection=false (so destroy can proceed)"
REGION="${GCP_REGION:-asia-south1}"
IMAGE=""
DESCRIBE_STATUS=0
IMAGE="$(current_cloud_run_image "${PROJECT_ID}" "${REGION}")" || DESCRIBE_STATUS=$?
if [[ "${DESCRIBE_STATUS}" -eq 1 ]]; then
  echo "Refusing to apply before destroy: Cloud Run describe failed (not a missing service)." >&2
  echo "Fix gcloud auth/network, then retry. Do not fall back to the hello image." >&2
  exit 1
fi
if [[ "${DESCRIBE_STATUS}" -eq 2 ]]; then
  echo "    Cloud Run ${CLOUD_RUN_API_SERVICE} is already absent; skipping deletion_protection apply"
  IMAGE="${HELLO_CLOUD_RUN_IMAGE}"
else
  run_terraform apply "${IMAGE}" -auto-approve -input=false || true
fi

echo "==> terraform destroy"
run_terraform destroy "${IMAGE}" -auto-approve -input=false

# Firebase Hosting is CLI-managed (not Terraform)
if command -v firebase >/dev/null 2>&1; then
  echo "==> Disabling Firebase Hosting (if present)"
  firebase hosting:disable --project "${PROJECT_ID}" --non-interactive \
    || echo "    (skipped — hosting already disabled or Firebase CLI not linked)"
else
  echo "==> firebase CLI not found — disable Hosting in Console if needed"
fi

echo "==> Done. GCP project ${PROJECT_ID} still exists (APIs / billing account intact)."
echo "    For zero cost / wipe project: make delete-project"
