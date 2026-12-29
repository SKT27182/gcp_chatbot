# =============================================================================
# Dev environment "director" — enables APIs, then builds chatbot cloud pieces.
#
# Story:
#   1) Turn on Google APIs for this project
#   2) Create Artifact Registry (Docker images) + Cloud Build push IAM
#   3) Create Firestore (chat history)
#   4) Create runtime SAs + roles (API + worker + push invoker)
#   5) Create Secret Manager shells
#   6) Create Cloud Run API + private worker (same image, different CMD)
#   7) Create Pub/Sub topic + OIDC push subscription (+ DLQ)
#
# Firebase Hosting (React) is NOT here — use make deploy-frontend (Firebase CLI).
# App knobs like LITELLM_MODEL come from root .env via additional_env_vars on deploy.
# =============================================================================

terraform {
  required_version = ">= 1.6.0"

  # Remote state is opt-in so existing local-state checkouts are not migrated
  # unexpectedly. After `make ensure-tfstate`, uncomment this block and run
  # `make tf-init`; backend.hcl supplies the project-specific bucket.
  # backend "gcs" {}

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  default_labels = {
    env        = var.environment
    app        = var.app_name
    managed_by = "terraform"
  }
}

locals {
  firestore_location = var.firestore_location != "" ? var.firestore_location : var.region

  apis = [
    "cloudresourcemanager.googleapis.com",
    "serviceusage.googleapis.com",
    "run.googleapis.com",
    "aiplatform.googleapis.com",
    "firestore.googleapis.com",
    "secretmanager.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "storage.googleapis.com",
    "iam.googleapis.com",
    "pubsub.googleapis.com",
    "firebase.googleapis.com",
    "firebasehosting.googleapis.com",
    "identitytoolkit.googleapis.com",
    "documentai.googleapis.com",
    "monitoring.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudscheduler.googleapis.com",
  ]

  common_labels = {
    env        = var.environment
    app        = var.app_name
    managed_by = "terraform"
  }

  cloud_run_base_env = {
    ENVIRONMENT                     = var.environment
    LOG_LEVEL                       = "INFO"
    CLOUD_PROVIDER                  = "gcp"
    GCP_PROJECT_ID                  = var.project_id
    GCP_REGION                      = var.region
    FIRESTORE_DATABASE              = var.firestore_database
    COST_LABEL_APP                  = var.app_name
    CHAT_HISTORY_LIMIT              = "20"
    JOBS_ENABLED                    = "true"
    PUBSUB_TOPIC                    = var.pubsub_topic_id
    JOB_LEASE_SECONDS               = "180"
    DOCUMENTS_ENABLED               = "true"
    DOCUMENT_PUBSUB_TOPIC           = var.document_pubsub_topic_id
    DOCUMENT_JOB_LEASE_SECONDS      = "780"
    DOCUMENT_WORKER_TIMEOUT_SECONDS = "450"
    GCS_DOCUMENTS_BUCKET            = "${var.project_id}-chatbot-docs"
    DOCUMENT_AI_LOCATION            = var.document_ai_location
    VERTEX_VECTOR_INDEX             = try(module.vertex_vector_search[0].index_id, "")
    VERTEX_VECTOR_INDEX_ENDPOINT    = try(module.vertex_vector_search[0].index_endpoint_id, "")
    VERTEX_VECTOR_PUBLIC_ENDPOINT_DOMAIN = try(
      module.vertex_vector_search[0].public_endpoint_domain,
      ""
    )
    VERTEX_VECTOR_DEPLOYED_INDEX_ID = try(module.vertex_vector_search[0].deployed_index_id, "")
  }

  # First create (`make tf-bootstrap`) uses Cloud Run's hello placeholder so the
  # service can exist before `make deploy-backend` pushes a real image. Do not
  # override CMD on that image (it has no uvicorn). Cloud Run `command` also
  # ignores image PATH, so the real worker uses the venv binary path.
  # Steady-state `make tf-apply` reads the live digest — it must never default
  # back to hello.
  placeholder_cloud_run_image = strcontains(var.cloud_run_image, "cloudrun/container/hello")

  extra_cors_origins = compact([
    for origin in split(",", var.cors_allowed_origins) : trimspace(origin)
  ])
  spa_cors_origins = distinct(concat(
    [
      "http://localhost:5173",
      "http://localhost:3000",
      "http://127.0.0.1:5173",
      "http://127.0.0.1:3000",
      "https://${var.project_id}.web.app",
      "https://${var.project_id}.firebaseapp.com",
    ],
    local.extra_cors_origins,
  ))
}

# -----------------------------------------------------------------------------
# 1) Enable APIs
# -----------------------------------------------------------------------------
resource "google_project_service" "apis" {
  for_each = toset(local.apis)

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# -----------------------------------------------------------------------------
# 2) Docker image repository
# -----------------------------------------------------------------------------
module "artifact_registry" {
  source = "../../modules/artifact_registry"

  project_id    = var.project_id
  location      = var.region
  repository_id = var.artifact_repo
  labels = merge(local.common_labels, {
    service = "artifact-registry"
  })

  depends_on = [google_project_service.apis]
}

data "google_project" "current" {
  project_id = var.project_id
}

# Cloud Build (legacy SA + default Compute SA) must push to Artifact Registry.
# New projects often run builds as the Compute SA; older ones use @cloudbuild.
resource "google_artifact_registry_repository_iam_member" "cloudbuild_writer" {
  for_each = toset([
    "serviceAccount:${data.google_project.current.number}@cloudbuild.gserviceaccount.com",
    "serviceAccount:${data.google_project.current.number}-compute@developer.gserviceaccount.com",
  ])

  project    = var.project_id
  location   = var.region
  repository = module.artifact_registry.repository_id
  role       = "roles/artifactregistry.writer"
  member     = each.value

  depends_on = [
    module.artifact_registry,
    google_project_service.apis,
  ]
}

resource "google_storage_bucket" "cloudbuild_source" {
  project                     = var.project_id
  name                        = "${var.project_id}-chatbot-cloudbuild-source"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true
  labels = merge(local.common_labels, {
    service = "cloud-build-source"
  })

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = 7
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "cloudbuild_source_reader" {
  bucket = google_storage_bucket.cloudbuild_source.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${data.google_project.current.number}-compute@developer.gserviceaccount.com"
}

# -----------------------------------------------------------------------------
# 3) Firestore database for chat history
# -----------------------------------------------------------------------------
module "firestore" {
  source = "../../modules/firestore"

  project_id  = var.project_id
  location    = local.firestore_location
  database_id = var.firestore_database

  depends_on = [google_project_service.apis]
}

# -----------------------------------------------------------------------------
# 4) Service accounts
# -----------------------------------------------------------------------------
module "iam" {
  source = "../../modules/iam"

  project_id = var.project_id
  account_id = var.runtime_service_account_id
  roles = [
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/firebaseauth.viewer", # verify_id_token(check_revoked=True) reads the Firebase user record
    "roles/logging.logWriter",
  ]

  depends_on = [google_project_service.apis]
}

module "iam_worker" {
  source = "../../modules/iam"

  project_id   = var.project_id
  account_id   = var.worker_service_account_id
  display_name = "Cloud Run worker for gcp-chatbot"
  roles = [
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/logging.logWriter",
  ]

  depends_on = [google_project_service.apis]
}

# OIDC identity used by Pub/Sub to invoke the private worker (no project-wide roles)
resource "google_service_account" "pubsub_push" {
  project      = var.project_id
  account_id   = var.pubsub_push_service_account_id
  display_name = "Pub/Sub push invoker for gcp-chatbot worker"

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "pubsub_push_documents" {
  project      = var.project_id
  account_id   = var.document_pubsub_push_service_account_id
  display_name = "Pub/Sub push invoker for gcp-chatbot ingest"

  depends_on = [google_project_service.apis]
}

# -----------------------------------------------------------------------------
# 5) Secret Manager shells
# -----------------------------------------------------------------------------
module "secret_manager" {
  source = "../../modules/secret_manager"

  project_id = var.project_id
  secret_ids = var.secret_ids
  accessor_members = [
    "serviceAccount:${module.iam.service_account_email}",
    "serviceAccount:${module.iam_worker.service_account_email}",
    "serviceAccount:${module.iam_ingest.service_account_email}",
  ]
  labels = merge(local.common_labels, {
    service = "secret-manager"
  })

  depends_on = [google_project_service.apis, module.iam, module.iam_worker, module.iam_ingest]
}

# -----------------------------------------------------------------------------
# 6) Cloud Run API (public invoker; app-level Firebase Auth)
# -----------------------------------------------------------------------------
module "cloud_run" {
  source = "../../modules/cloud_run"

  project_id            = var.project_id
  location              = var.region
  service_name          = var.cloud_run_service
  image                 = var.cloud_run_image
  service_account_email = module.iam.service_account_email
  allow_unauthenticated = var.allow_unauthenticated
  min_instances         = 0
  max_instances         = var.max_instances
  labels = merge(local.common_labels, {
    service = "cloud-run"
  })

  env_vars = merge(var.additional_env_vars, local.cloud_run_base_env, {
    GCS_DOCUMENTS_BUCKET  = module.gcs_documents.bucket_name
    DOCUMENT_AI_PROCESSOR = google_document_ai_processor.layout.id
  })

  secret_env_vars = {
    LITELLM_API_KEY = "litellm-api-key"
  }

  depends_on = [
    google_project_service.apis,
    module.artifact_registry,
    module.firestore,
    module.iam,
    module.secret_manager,
    module.gcs_documents,
    google_document_ai_processor.layout,
  ]
}

# Worker request timeout (90s) < Pub/Sub ack (120s) < job lease (180s).
# Equal values raced: Cloud Run could still be running when the ack expired
# and a retry claimed the same job.
module "cloud_run_worker" {
  source = "../../modules/cloud_run"

  project_id            = var.project_id
  location              = var.region
  service_name          = var.worker_cloud_run_service
  image                 = var.cloud_run_image
  service_account_email = module.iam_worker.service_account_email
  allow_unauthenticated = false
  min_instances         = 0
  max_instances         = var.worker_max_instances
  timeout               = "90s"
  labels = merge(local.common_labels, {
    service = "cloud-run-worker"
  })

  container_command = local.placeholder_cloud_run_image ? null : ["/app/.venv/bin/uvicorn"]
  container_args = local.placeholder_cloud_run_image ? null : [
    "app.worker.main:app",
    "--host", "0.0.0.0",
    "--port", "8080",
  ]

  env_vars = merge(var.additional_env_vars, local.cloud_run_base_env, {
    APP_NAME = "gcp-chatbot-worker"
  })

  secret_env_vars = {
    LITELLM_API_KEY = "litellm-api-key"
  }

  depends_on = [
    google_project_service.apis,
    module.artifact_registry,
    module.firestore,
    module.iam_worker,
    module.secret_manager,
  ]
}

# Pub/Sub push SA may invoke the worker
resource "google_cloud_run_v2_service_iam_member" "worker_invoker" {
  project  = var.project_id
  location = var.region
  name     = module.cloud_run_worker.service_name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.pubsub_push.email}"
}

# -----------------------------------------------------------------------------
# 8) Pub/Sub topic + push subscription + DLQ
# -----------------------------------------------------------------------------
module "pubsub" {
  source = "../../modules/pubsub"

  project_id                      = var.project_id
  project_number                  = data.google_project.current.number
  topic_id                        = var.pubsub_topic_id
  dlq_topic_id                    = var.pubsub_dlq_topic_id
  subscription_id                 = var.pubsub_subscription_id
  dlq_subscription_id             = var.pubsub_dlq_subscription_id
  push_endpoint                   = "${module.cloud_run_worker.service_uri}/internal/pubsub/title"
  oidc_audience                   = module.cloud_run_worker.service_uri
  ack_deadline_seconds            = 120
  max_delivery_attempts           = 20
  push_service_account_email      = google_service_account.pubsub_push.email
  publisher_service_account_email = module.iam.service_account_email
  labels = merge(local.common_labels, {
    service = "pubsub"
  })

  depends_on = [
    google_project_service.apis,
    module.cloud_run_worker,
    google_cloud_run_v2_service_iam_member.worker_invoker,
  ]
}

# -----------------------------------------------------------------------------
# 9) Document AI Layout Parser (us)
# -----------------------------------------------------------------------------
# Firestore vector indexes on `rag_chunks` are NOT Terraform resources.
# find_nearest is COLLECTION scope (users/{uid}/rag_chunks). google_firestore_index
# Create 409s on retry while Get/List 404, so Terraform never records state.
# scripts/tf.sh apply and deploy_backend.sh run ensure_firestore_vector_indexes.sh.
resource "google_document_ai_processor" "layout" {
  project      = var.project_id
  location     = var.document_ai_location
  display_name = "chatbot-layout-parser"
  type         = "LAYOUT_PARSER_PROCESSOR"

  depends_on = [google_project_service.apis]
}

# -----------------------------------------------------------------------------
# 10) Ingest identity + private Cloud Run + document Pub/Sub
# -----------------------------------------------------------------------------
module "iam_ingest" {
  source = "../../modules/iam"

  project_id   = var.project_id
  account_id   = var.ingest_service_account_id
  display_name = "Cloud Run ingest worker for gcp-chatbot"
  roles = [
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/logging.logWriter",
    "roles/documentai.apiUser",
  ]

  depends_on = [google_project_service.apis]
}

# Cloud Run SA must sign GCS URLs (IAM signBlob) as itself.
resource "google_service_account_iam_member" "api_signblob" {
  service_account_id = module.iam.service_account_name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${module.iam.service_account_email}"
}

module "gcs_documents" {
  source = "../../modules/gcs_documents"

  project_id                   = var.project_id
  bucket_name                  = "${var.project_id}-chatbot-docs"
  location                     = var.region
  api_service_account_email    = module.iam.service_account_email
  ingest_service_account_email = module.iam_ingest.service_account_email
  cors_origins                 = local.spa_cors_origins
  labels = merge(local.common_labels, {
    service = "gcs-documents"
  })

  depends_on = [google_project_service.apis]
}

# Ingest timeout (480s) < Pub/Sub ack (600s) < job lease (780s).
module "cloud_run_ingest" {
  source = "../../modules/cloud_run"

  project_id                       = var.project_id
  location                         = var.region
  service_name                     = var.ingest_cloud_run_service
  image                            = var.cloud_run_image
  service_account_email            = module.iam_ingest.service_account_email
  allow_unauthenticated            = false
  min_instances                    = 0
  max_instances                    = var.ingest_max_instances
  timeout                          = "480s"
  cpu                              = "2"
  memory                           = "2Gi"
  max_instance_request_concurrency = 1
  labels = merge(local.common_labels, {
    service = "cloud-run-ingest"
  })

  container_command = local.placeholder_cloud_run_image ? null : ["/app/.venv/bin/uvicorn"]
  container_args = local.placeholder_cloud_run_image ? null : [
    "app.worker.ingest:app",
    "--host", "0.0.0.0",
    "--port", "8080",
  ]

  env_vars = merge(var.additional_env_vars, local.cloud_run_base_env, {
    APP_NAME              = "gcp-chatbot-ingest"
    DOCUMENT_AI_PROCESSOR = google_document_ai_processor.layout.id
    GCS_DOCUMENTS_BUCKET  = module.gcs_documents.bucket_name
  })

  secret_env_vars = {
    LITELLM_API_KEY = "litellm-api-key"
  }

  depends_on = [
    google_project_service.apis,
    module.artifact_registry,
    module.firestore,
    module.iam_ingest,
    module.secret_manager,
    module.gcs_documents,
    google_document_ai_processor.layout,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "ingest_invoker" {
  project  = var.project_id
  location = var.region
  name     = module.cloud_run_ingest.service_name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.pubsub_push_documents.email}"
}

module "pubsub_documents" {
  source = "../../modules/pubsub"

  project_id                      = var.project_id
  project_number                  = data.google_project.current.number
  topic_id                        = var.document_pubsub_topic_id
  dlq_topic_id                    = var.document_pubsub_dlq_topic_id
  subscription_id                 = var.document_pubsub_subscription_id
  dlq_subscription_id             = var.document_pubsub_dlq_subscription_id
  push_endpoint                   = "${module.cloud_run_ingest.service_uri}/internal/pubsub/document"
  oidc_audience                   = module.cloud_run_ingest.service_uri
  ack_deadline_seconds            = 600
  max_delivery_attempts           = 20
  push_service_account_email      = google_service_account.pubsub_push_documents.email
  publisher_service_account_email = module.iam.service_account_email
  labels = merge(local.common_labels, {
    service = "pubsub-documents"
  })

  depends_on = [
    google_project_service.apis,
    module.cloud_run_ingest,
    google_cloud_run_v2_service_iam_member.ingest_invoker,
  ]
}

# Reconciler republishes via the document-jobs topic.
resource "google_pubsub_topic_iam_member" "ingest_publisher" {
  project = var.project_id
  topic   = var.document_pubsub_topic_id
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${module.iam_ingest.service_account_email}"

  depends_on = [module.pubsub_documents]
}

module "document_reconcile_scheduler" {
  source = "../../modules/scheduler"

  project_id                 = var.project_id
  project_number             = data.google_project.current.number
  region                     = var.region
  job_name                   = "gcp-chatbot-document-reconcile"
  schedule                   = "*/5 * * * *"
  uri                        = "${module.cloud_run_ingest.service_uri}/internal/reconcile"
  audience                   = module.cloud_run_ingest.service_uri
  cloud_run_service          = module.cloud_run_ingest.service_name
  invoker_service_account_id = "gcp-chatbot-reconcile"
  labels = merge(local.common_labels, {
    service = "scheduler-reconcile"
  })

  depends_on = [
    google_project_service.apis,
    module.cloud_run_ingest,
  ]
}

# -----------------------------------------------------------------------------
# 11) Vertex Vector Search (off by default — deployed replica bills continuously)
# -----------------------------------------------------------------------------
module "vertex_vector_search" {
  count  = var.enable_vertex_vector_search ? 1 : 0
  source = "../../modules/vertex_vector_search"

  project_id         = var.project_id
  location           = var.vertex_vector_search_location
  contents_delta_uri = "gs://${module.gcs_documents.bucket_name}/vertex-index-bootstrap/"
  labels = merge(local.common_labels, {
    service = "vertex-vector-search"
  })

  depends_on = [
    google_project_service.apis,
    module.gcs_documents,
  ]
}

# -----------------------------------------------------------------------------
# 12) Monitoring and optional billing budget
# -----------------------------------------------------------------------------
module "monitoring" {
  count  = var.enable_monitoring ? 1 : 0
  source = "../../modules/monitoring"

  project_id           = var.project_id
  notification_email   = var.monitoring_notification_email
  billing_account_id   = var.billing_account_id
  monthly_budget_units = var.monthly_budget_units
  cloud_run_service_regex = join("|", [
    var.cloud_run_service,
    var.worker_cloud_run_service,
    var.ingest_cloud_run_service,
  ])
  pubsub_subscription_regex = join("|", [
    var.pubsub_subscription_id,
    var.pubsub_dlq_subscription_id,
    var.document_pubsub_subscription_id,
    var.document_pubsub_dlq_subscription_id,
  ])

  depends_on = [google_project_service.apis]
}
