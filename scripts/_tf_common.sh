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

validate_local_tfstate_project() {
  local expected_project="$1"
  local state_file
  state_file="$(tf_dir)/terraform.tfstate"
  [[ -f "${state_file}" ]] || return 0
  python3 - "${state_file}" "${expected_project}" <<'PY'
import json
import sys

state_path, expected = sys.argv[1:3]
with open(state_path, encoding="utf-8") as handle:
    state = json.load(handle)
projects = set()
for resource in state.get("resources", []):
    for instance in resource.get("instances", []):
        attrs = instance.get("attributes") or {}
        project = attrs.get("project")
        if isinstance(project, str) and project:
            projects.add(project)
wrong = sorted(project for project in projects if project != expected)
if wrong:
    raise SystemExit(
        f"Local Terraform state contains project(s) {wrong}, expected {expected}. "
        "Refusing to continue."
    )
PY
}

backup_local_tfstate() {
  local dir state_file backup_dir stamp
  dir="$(tf_dir)"
  state_file="${dir}/terraform.tfstate"
  [[ -f "${state_file}" ]] || return 0
  backup_dir="${dir}/.state-backups"
  mkdir -p "${backup_dir}"
  stamp="$(date +%Y%m%d-%H%M%S)"
  cp "${state_file}" "${backup_dir}/terraform.tfstate.${stamp}.bak"
  echo "Backed up local Terraform state to .state-backups/terraform.tfstate.${stamp}.bak"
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
  # JOBS_ENABLED / PUBSUB_TOPIC / JOB_LEASE_SECONDS / DOCUMENTS_ENABLED /
  # DOCUMENT_PUBSUB_TOPIC / GCS / Document AI / Vertex index are Cloud Run / Terraform-owned.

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
  local project_id region cors_origins
  project_id="$(tf_require_project)"
  region="${GCP_REGION:-asia-south1}"
  cors_origins="${CORS_ALLOWED_ORIGINS:-${CORS_ORIGINS:-}}"
  local dir
  dir="$(tf_dir)"

  if [[ -f "${dir}/backend.hcl" ]]; then
    echo "This project is configured for local Terraform state; remove stale backend.hcl before continuing." >&2
    return 1
  fi
  validate_local_tfstate_project "${project_id}"
  if [[ "${action}" == "apply" || "${action}" == "destroy" ]]; then
    backup_local_tfstate
  fi

  terraform -chdir="${dir}" init -input=false
  terraform -chdir="${dir}" "${action}" \
    -var="project_id=${project_id}" \
    -var="region=${region}" \
    -var="cloud_run_image=${image}" \
    -var="additional_env_vars=${extra_env}" \
    -var="cors_allowed_origins=${cors_origins}" \
    "$@"

  if [[ "${action}" == "apply" ]]; then
    ensure_firestore_vector_indexes "${project_id}"
  fi
}

# Firestore vector indexes are not google_firestore_index resources (Create 409 /
# Get 404). Idempotent gcloud create after a successful apply.
ensure_firestore_vector_indexes() {
  local project_id="${1:-}"
  if [[ -z "${project_id}" ]]; then
    project_id="$(tf_require_project)"
  fi
  local database
  database="$(terraform -chdir="$(tf_dir)" output -raw firestore_database)"
  local script
  script="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/ensure_firestore_vector_indexes.sh"
  bash "${script}" "${project_id}" "${database}"
}
