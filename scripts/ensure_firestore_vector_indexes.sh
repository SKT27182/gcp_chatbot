#!/usr/bin/env bash
# Idempotent Firestore vector indexes for RAG on users/{uid}/rag_chunks.
# find_nearest on that subcollection is query-scope COLLECTION (not COLLECTION_GROUP).
# Not managed by google_firestore_index: Create 409s on retry while Get/List 404,
# so Terraform cannot import or refresh them. Treat ALREADY_EXISTS as success.
set -euo pipefail

PROJECT_ID="${1:-${GCP_PROJECT_ID:-}}"
DATABASE="${2:-}"
if [[ -z "${DATABASE}" ]]; then
  DATABASE="${FIRESTORE_DATABASE:-}"
fi
if [[ -z "${DATABASE}" ]]; then
  DATABASE="(default)"
fi

if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "Usage: $0 <project_id> [database]" >&2
  echo "Or set GCP_PROJECT_ID (and optional FIRESTORE_DATABASE) in the environment." >&2
  exit 1
fi

# Create one composite vector index. gcloud waits until READY unless --async.
# Duplicate creates return 409 / ALREADY_EXISTS even when GetIndex 404s.
create_or_exists() {
  local name="$1"
  shift
  local tmp err
  tmp="$(mktemp "${TMPDIR:-/tmp}/fs-idx.XXXXXX")"
  if gcloud firestore indexes composite create \
    --project="${PROJECT_ID}" \
    --database="${DATABASE}" \
    --collection-group=rag_chunks \
    --query-scope=COLLECTION \
    --density=sparse-all \
    "$@" \
    >"${tmp}" 2>&1; then
    echo "Created Firestore vector index: ${name}"
    cat "${tmp}"
    rm -f "${tmp}"
    return 0
  fi
  err="$(cat "${tmp}")"
  rm -f "${tmp}"
  if grep -qiE 'ALREADY_EXISTS|already exists|Error 409|409:' <<<"${err}"; then
    echo "Firestore vector index already exists: ${name}"
    return 0
  fi
  echo "${err}" >&2
  return 1
}

echo "==> Ensuring Firestore vector indexes  project=${PROJECT_ID}  database=${DATABASE}"

create_or_exists "rag_chunks embedding (768-d)" \
  --field-config='^|^field-path=embedding|vector-config={"dimension":768,"flat":{}}'

create_or_exists "rag_chunks document_id + embedding" \
  --field-config='field-path=document_id,order=ascending' \
  --field-config='^|^field-path=embedding|vector-config={"dimension":768,"flat":{}}'

create_or_exists "rag_chunks document_id + generation + embedding" \
  --field-config='field-path=document_id,order=ascending' \
  --field-config='field-path=generation,order=ascending' \
  --field-config='^|^field-path=embedding|vector-config={"dimension":768,"flat":{}}'
