#!/usr/bin/env bash
# Terraform wrapper: never default Cloud Run back to the hello placeholder.
#   scripts/tf.sh plan
#   scripts/tf.sh apply
#   scripts/tf.sh apply --bootstrap   # first create only (hello image)
#   scripts/tf.sh destroy
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_load_root_env.sh"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_tf_common.sh"

usage() {
  cat <<'EOF'
Usage: scripts/tf.sh <plan|apply|destroy> [--bootstrap] [--auto-approve]

  plan           Preview changes using the currently deployed Cloud Run image
  apply          Apply infra without replacing a live image with hello
  apply --bootstrap
                 First apply only: create API + worker with the hello placeholder
  destroy        Tear down Terraform resources (hello image is fine here)
EOF
}

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

ACTION="$1"
shift

BOOTSTRAP=0
TF_FLAGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bootstrap)
      BOOTSTRAP=1
      shift
      ;;
    --auto-approve|-auto-approve)
      TF_FLAGS+=("-auto-approve" "-input=false")
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      TF_FLAGS+=("$1")
      shift
      ;;
  esac
done

case "${ACTION}" in
  plan|apply|destroy) ;;
  *)
    usage
    exit 1
    ;;
esac

if [[ "${BOOTSTRAP}" == "1" && "${ACTION}" != "apply" ]]; then
  echo "--bootstrap is only valid with apply" >&2
  exit 1
fi

PROJECT_ID="$(tf_require_project)"
REGION="${GCP_REGION:-asia-south1}"

if [[ "${ACTION}" == "destroy" ]]; then
  IMAGE="${HELLO_CLOUD_RUN_IMAGE}"
else
  IMAGE="$(resolve_tf_cloud_run_image "${BOOTSTRAP}" "${PROJECT_ID}" "${REGION}")"
fi

echo "==> terraform ${ACTION}  project=${PROJECT_ID}  image=${IMAGE}"
if [[ "${BOOTSTRAP}" == "1" ]]; then
  echo "    bootstrap: hello placeholder (no worker uvicorn override)"
fi

# Bash 3.2 (macOS) with `set -u` treats "${arr[@]}" as unbound when arr is empty.
if [[ ${#TF_FLAGS[@]} -gt 0 ]]; then
  run_terraform "${ACTION}" "${IMAGE}" "${TF_FLAGS[@]}"
else
  run_terraform "${ACTION}" "${IMAGE}"
fi
