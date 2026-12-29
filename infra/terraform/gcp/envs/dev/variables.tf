# Inputs for envs/dev — set real values in terraform.tfvars (project_id, …).
# cloud_run_image and additional_env_vars have no defaults: make tf-bootstrap
# (hello placeholder), make deploy-backend (digest pin), and make tf-apply
# (read the live Cloud Run image) all pass them explicitly.

variable "project_id" {
  description = "GCP project ID (must match root .env GCP_PROJECT_ID)"
  type        = string
}

variable "environment" {
  description = "Billing/resource label env (e.g. dev, staging, prod)"
  type        = string
  default     = "dev"
}

variable "app_name" {
  description = "Billing/resource label app — filter Billing by labels.app"
  type        = string
  default     = "chatbot"
}

variable "region" {
  description = "Primary region for Cloud Run and Artifact Registry"
  type        = string
  default     = "asia-south1"
}

variable "firestore_location" {
  description = "Firestore location_id; empty string ⇒ use var.region"
  type        = string
  default     = ""
}

variable "firestore_database" {
  description = "Must be '(default)' for the default DB (include parentheses)"
  type        = string
  default     = "(default)"
}

variable "artifact_repo" {
  description = "Artifact Registry repository id"
  type        = string
  default     = "gcp-chatbot"
}

variable "runtime_service_account_id" {
  description = "Short SA name for the API Cloud Run service"
  type        = string
  default     = "gcp-chatbot-run"
}

variable "worker_service_account_id" {
  description = "Short SA name for the worker Cloud Run service"
  type        = string
  default     = "gcp-chatbot-worker"
}

variable "pubsub_push_service_account_id" {
  description = "Short SA name used by Pub/Sub OIDC to invoke the worker"
  type        = string
  default     = "gcp-chatbot-pubsub-push"
}

variable "cloud_run_service" {
  description = "API Cloud Run service name"
  type        = string
  default     = "gcp-chatbot-api"
}

variable "worker_cloud_run_service" {
  description = "Worker Cloud Run service name"
  type        = string
  default     = "gcp-chatbot-worker"
}

variable "cloud_run_image" {
  description = "Container image URL shared by API + worker. Required — no hello default. First create: make tf-bootstrap. Later: make tf-apply reads the live digest; make deploy-backend pins a new digest."
  type        = string

  validation {
    condition     = length(trimspace(var.cloud_run_image)) > 0
    error_message = "cloud_run_image is required. Use make tf-bootstrap (first create), make tf-apply (keep live image), or make deploy-backend (new digest)."
  }
}

variable "additional_env_vars" {
  description = "App env from root .env (LITELLM_MODEL, GCP_LOCATION, …). Required so a bare apply cannot wipe Cloud Run env. Job flags are Terraform-owned, not this map."
  type        = map(string)

  validation {
    condition = length(setintersection(
      toset(keys(var.additional_env_vars)),
      toset([
        "CLOUD_PROVIDER",
        "GCP_PROJECT_ID",
        "GCP_REGION",
        "FIRESTORE_DATABASE",
        "JOBS_ENABLED",
        "PUBSUB_TOPIC",
        "JOB_LEASE_SECONDS",
        "DOCUMENTS_ENABLED",
        "DOCUMENT_PUBSUB_TOPIC",
        "DOCUMENT_JOB_LEASE_SECONDS",
        "DOCUMENT_WORKER_TIMEOUT_SECONDS",
        "GCS_DOCUMENTS_BUCKET",
        "DOCUMENT_AI_PROCESSOR",
        "VERTEX_VECTOR_INDEX",
        "VERTEX_VECTOR_INDEX_ENDPOINT",
        "VERTEX_VECTOR_PUBLIC_ENDPOINT_DOMAIN",
        "VERTEX_VECTOR_DEPLOYED_INDEX_ID",
      ])
    )) == 0
    error_message = "additional_env_vars contains Terraform-owned infrastructure keys."
  }
}

variable "allow_unauthenticated" {
  description = "Public Cloud Run invoker for the API (Phase-1 learning)"
  type        = bool
  default     = true
}

variable "max_instances" {
  type    = number
  default = 3
}

variable "worker_max_instances" {
  type    = number
  default = 3
}

variable "secret_ids" {
  description = "Secret Manager IDs to create (real values via make push-secrets)"
  type        = set(string)
  default     = ["litellm-api-key"]
}

variable "pubsub_topic_id" {
  description = "Pub/Sub topic for async jobs"
  type        = string
  default     = "chat-jobs"
}

variable "pubsub_dlq_topic_id" {
  description = "Dead-letter topic for failed job deliveries"
  type        = string
  default     = "chat-jobs-dlq"
}

variable "pubsub_subscription_id" {
  description = "Push subscription that invokes the worker"
  type        = string
  default     = "chat-jobs-worker"
}

variable "pubsub_dlq_subscription_id" {
  description = "Pull subscription on the DLQ for inspection"
  type        = string
  default     = "chat-jobs-dlq-pull"
}

variable "ingest_service_account_id" {
  description = "Short SA name for the ingest Cloud Run service"
  type        = string
  default     = "gcp-chatbot-ingest"
}

variable "ingest_cloud_run_service" {
  description = "Ingest worker Cloud Run service name"
  type        = string
  default     = "gcp-chatbot-ingest"
}

variable "ingest_max_instances" {
  type    = number
  default = 3
}

variable "document_pubsub_topic_id" {
  type    = string
  default = "document-jobs"
}

variable "document_pubsub_dlq_topic_id" {
  type    = string
  default = "document-jobs-dlq"
}

variable "document_pubsub_subscription_id" {
  type    = string
  default = "document-jobs-worker"
}

variable "document_pubsub_dlq_subscription_id" {
  type    = string
  default = "document-jobs-dlq-pull"
}

variable "document_pubsub_push_service_account_id" {
  description = "Short SA name used by Pub/Sub OIDC to invoke the ingest worker"
  type        = string
  default     = "gcp-chatbot-docs-push"
}

variable "document_ai_location" {
  description = "Document AI processor location (Layout Parser is regional, typically us)"
  type        = string
  default     = "us"
}

variable "enable_vertex_vector_search" {
  description = "Create and deploy a Vertex Vector Search replica. Default false — a deployed index bills ~$70/month with no scale-to-zero. Flip true for a smoke test, then false to undeploy."
  type        = bool
  default     = false
}

variable "vertex_vector_search_location" {
  description = "Matching Engine region (may differ from Cloud Run)"
  type        = string
  default     = "us-central1"
}

variable "cors_allowed_origins" {
  description = "Comma-separated extra SPA origins (custom domain). Same value as CORS_ALLOWED_ORIGINS in root .env. Applied to the documents bucket CORS for signed PUT/GET, not only Cloud Run."
  type        = string
  default     = ""
}

variable "enable_monitoring" {
  description = "Create baseline Cloud Monitoring alert policies"
  type        = bool
  default     = true
}

variable "monitoring_notification_email" {
  description = "Email notification channel for alerts; required when enable_monitoring=true"
  type        = string
  default     = ""

  validation {
    condition = (
      !var.enable_monitoring ||
      length(trimspace(var.monitoring_notification_email)) > 0
    )
    error_message = "monitoring_notification_email is required when enable_monitoring=true; otherwise set enable_monitoring=false."
  }
}

variable "billing_account_id" {
  description = "Billing account ID for a project budget; empty disables budget creation"
  type        = string
  default     = ""
}

variable "monthly_budget_units" {
  description = "Monthly budget in whole USD units when billing_account_id is set"
  type        = number
  default     = 20
}
