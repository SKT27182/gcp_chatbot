#!/usr/bin/env bash
# List or replay Pub/Sub dead-letter subscriptions.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/_load_root_env.sh"

ACTION="${1:-list}"
KIND="${2:-all}"
PROJECT_ID="${GCP_PROJECT_ID:?Set GCP_PROJECT_ID in root .env}"
LIMIT="${DLQ_LIMIT:-10}"

subs=()
case "${KIND}" in
  title) subs+=("chat-jobs-dlq-pull") ;;
  document) subs+=("document-jobs-dlq-pull") ;;
  all)
    subs+=("chat-jobs-dlq-pull")
    subs+=("document-jobs-dlq-pull")
    ;;
  *)
    echo "Usage: $0 [list|replay] [all|title|document]" >&2
    exit 1
    ;;
esac

for sub in "${subs[@]}"; do
  echo "==> ${ACTION} ${sub}"
  if [[ "${ACTION}" == "list" ]]; then
    gcloud pubsub subscriptions pull "${sub}" \
      --project="${PROJECT_ID}" \
      --limit="${LIMIT}" \
      --format="table(message.messageId,message.attributes)"
  elif [[ "${ACTION}" == "replay" ]]; then
    echo "Seek the live subscription to replay DLQ messages via the Cloud Console or:"
    echo "  gcloud pubsub subscriptions seek <live-sub> --snapshot=... --project=${PROJECT_ID}"
    echo "For a one-off republish, pull + publish the payload to the live topic."
  else
    echo "Unknown action ${ACTION}" >&2
    exit 1
  fi
done
