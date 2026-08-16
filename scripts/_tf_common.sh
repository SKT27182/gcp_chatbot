#!/usr/bin/env bash
# Shared Terraform helpers for bootstrap / plan / apply / deploy.
# Source after _load_root_env.sh. Callers should `set -euo pipefail`.

HELLO_CLOUD_RUN_IMAGE="${HELLO_CLOUD_RUN_IMAGE:-us-docker.pkg.dev/cloudrun/container/hello}"
CLOUD_RUN_API_SERVICE="${CLOUD_RUN_API_SERVICE:-gcp-chatbot-api}"

_tf_root_dir() {
  echo "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
}

tf_dir() {
  echo "$(_tf_root_dir)/infra/terraform/gcp/envs/dev"
}

tf_require_project() {
  local project_id="${GCP_PROJECT_ID:-}"
  if [[ -z "${project_id}" || "${project_id}" == "(unset)" ]]; then
    echo "Set GCP_PROJECT_ID in root .env" >&2
    return 1
  fi
  echo "${project_id}"
}

# App knobs from root .env → Cloud Run. Job enablement/topic/lease stay Terraform-owned.
build_additional_env_vars() {
  local additional_env_vars="{"
  local first=true

  _add_var() {
    local name="$1"
    local val="${!name:-}"
    if [[ -n "${val}" ]]; then
      if [[ "${first}" == false ]]; then
        additional_env_vars="${additional_env_vars},"
      fi
      val="${val//\\/\\\\}"
      val="${val//\"/\\\"}"
      additional_env_vars="${additional_env_vars}\"${name}\":\"${val}\""
      first=false
    fi
  }

  _add_var "LITELLM_MODEL"
  _add_var "LITELLM_BASE_URL"
  _add_var "GCP_LOCATION"
  _add_var "CORS_ALLOWED_ORIGINS"
  _add_var "CORS_ORIGINS"
  _add_var "CHAT_HISTORY_LIMIT"
  _add_var "LOG_LEVEL"
  _add_var "COST_LABEL_APP"
  _add_var "FIREBASE_PROJECT_ID"
  # JOBS_ENABLED / PUBSUB_TOPIC / JOB_LEASE_SECONDS are Cloud Run / Terraform-owned.
  # FIRESTORE_DATABASE stays Terraform-owned.

  additional_env_vars="${additional_env_vars}}"
  echo "${additional_env_vars}"
}

# stdout: image URI on success.
# return 0 = described, 2 = service missing (NOT_FOUND), 1 = other gcloud failure.
current_cloud_run_image() {
  local project_id="$1"
  local region="$2"
  local err_file out
  err_file="$(mktemp "${TMPDIR:-/tmp}/gcr-describe.XXXXXX")"
  if out="$(gcloud run services describe "${CLOUD_RUN_API_SERVICE}" \
    --project="${project_id}" \
    --region="${region}" \
    --format='value(spec.template.spec.containers[0].image)' 2>"${err_file}")"; then
    rm -f "${err_file}"
    if [[ -z "${out}" ]]; then
      echo "gcloud described ${CLOUD_RUN_API_SERVICE} but returned an empty image" >&2
      return 1
    fi
    echo "${out}"
    return 0
  fi
  local err
  err="$(cat "${err_file}")"
  rm -f "${err_file}"
  if grep -qiE 'NOT_FOUND|Cannot find service' <<<"${err}"; then
    return 2
  fi
  echo "Failed to describe Cloud Run service ${CLOUD_RUN_API_SERVICE}:" >&2
  echo "${err}" >&2
  return 1
}

is_hello_cloud_run_image() {
  local image="$1"
  [[ "${image}" == *"cloudrun/container/hello"* ]]
}

# Pin a tagged Artifact Registry image to a digest when possible.
pin_cloud_run_image_digest() {
  local image="$1"
  if [[ -z "${image}" ]] || is_hello_cloud_run_image "${image}" || [[ "${image}" == *"@sha256:"* ]]; then
    echo "${image}"
    return 0
  fi
  local digest
  digest="$(gcloud artifacts docker images describe "${image}" --format='value(image_summary.digest)' 2>/dev/null || true)"
  if [[ -z "${digest}" ]]; then
    echo "${image}"
    return 0
  fi
  echo "${image%:*}@${digest}"
}

# Bootstrap: hello placeholder. Otherwise: currently deployed API image (required).
# Auth/network describe failures are fatal — never treat them as "service missing".
resolve_tf_cloud_run_image() {
  local bootstrap="${1:-0}"
  local project_id="$2"
  local region="$3"
  local current="" status=0
  current="$(current_cloud_run_image "${project_id}" "${region}")" || status=$?

  if [[ "${status}" -eq 1 ]]; then
    return 1
  fi

  if [[ "${bootstrap}" == "1" ]]; then
    if [[ "${status}" -eq 0 ]] && ! is_hello_cloud_run_image "${current}"; then
      echo "Refusing bootstrap: ${CLOUD_RUN_API_SERVICE} already serves:" >&2
      echo "  ${current}" >&2
      echo "Use make tf-apply (keeps the live image) or make deploy-backend (rolls a new digest)." >&2
      return 1
    fi
    echo "${HELLO_CLOUD_RUN_IMAGE}"
    return 0
  fi

  if [[ "${status}" -eq 2 ]]; then
    echo "No Cloud Run image is deployed yet." >&2
    echo "First-time infra: make tf-bootstrap" >&2
    echo "Then: make deploy-backend" >&2
    echo "Later applies: make tf-apply (preserves the live digest + app env)." >&2
    return 1
  fi

  pin_cloud_run_image_digest "${current}"
}

run_terraform() {
  local action="$1"
  shift
  local image="$1"
  shift
  local extra_env
  extra_env="$(build_additional_env_vars)"
  local project_id region
  project_id="$(tf_require_project)"
  region="${GCP_REGION:-asia-south1}"
  local dir
  dir="$(tf_dir)"

  terraform -chdir="${dir}" init -input=false
  terraform -chdir="${dir}" "${action}" \
    -var="project_id=${project_id}" \
    -var="region=${region}" \
    -var="cloud_run_image=${image}" \
    -var="additional_env_vars=${extra_env}" \
    "$@"
}
