# Cloud Scheduler OIDC job that hits a private Cloud Run endpoint.

variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "region" {
  description = "Scheduler and Cloud Run region"
  type        = string
}

variable "job_name" {
  description = "Cloud Scheduler job id"
  type        = string
}

variable "schedule" {
  description = "Unix cron schedule"
  type        = string
  default     = "*/5 * * * *"
}

variable "uri" {
  description = "HTTPS target including path"
  type        = string
}

variable "audience" {
  description = "OIDC audience — Cloud Run service URI (no path)"
  type        = string
}

variable "cloud_run_service" {
  description = "Cloud Run service name granted run.invoker"
  type        = string
}

variable "invoker_service_account_id" {
  description = "Short SA name used by Scheduler OIDC"
  type        = string
}

variable "labels" {
  description = "Resource labels for billing attribution"
  type        = map(string)
  default     = {}
}

variable "project_number" {
  description = "Stable project number resolved by the root module before service updates"
  type        = string
}

resource "google_service_account" "invoker" {
  project      = var.project_id
  account_id   = var.invoker_service_account_id
  display_name = "Cloud Scheduler OIDC invoker for ${var.job_name}"
}

resource "google_service_account_iam_member" "scheduler_actas" {
  service_account_id = google_service_account.invoker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:service-${var.project_number}@gcp-sa-cloudscheduler.iam.gserviceaccount.com"
}

resource "google_cloud_run_v2_service_iam_member" "invoker" {
  project  = var.project_id
  location = var.region
  name     = var.cloud_run_service
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.invoker.email}"
}

resource "google_cloud_scheduler_job" "http" {
  project          = var.project_id
  region           = var.region
  name             = var.job_name
  description      = "Sweep stuck documents and drain the job outbox"
  schedule         = var.schedule
  time_zone        = "Etc/UTC"
  attempt_deadline = "180s"

  retry_config {
    retry_count = 2
  }

  http_target {
    http_method = "POST"
    uri         = var.uri

    oidc_token {
      service_account_email = google_service_account.invoker.email
      audience              = var.audience
    }
  }

  depends_on = [
    google_service_account_iam_member.scheduler_actas,
    google_cloud_run_v2_service_iam_member.invoker,
  ]
}

output "job_name" {
  value = google_cloud_scheduler_job.http.name
}

output "invoker_service_account" {
  value = google_service_account.invoker.email
}
