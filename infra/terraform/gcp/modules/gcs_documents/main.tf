# Private GCS bucket for document sources and figure crops.

variable "project_id" {
  type = string
}

variable "bucket_name" {
  description = "Globally unique bucket name"
  type        = string
}

variable "location" {
  type    = string
  default = "ASIA-SOUTH1"
}

variable "labels" {
  type    = map(string)
  default = {}
}

variable "cors_origins" {
  type    = list(string)
  default = []
}

variable "api_service_account_email" {
  type = string
}

variable "ingest_service_account_email" {
  type = string
}

variable "force_destroy" {
  type    = bool
  default = true
}

resource "google_storage_bucket" "documents" {
  project                     = var.project_id
  name                        = var.bucket_name
  location                    = var.location
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.force_destroy
  labels                      = var.labels

  cors {
    origin          = var.cors_origins
    method          = ["GET", "PUT", "HEAD", "OPTIONS"]
    response_header = ["*"]
    max_age_seconds = 3600
  }

  lifecycle_rule {
    action {
      type = "AbortIncompleteMultipartUpload"
    }
    condition {
      age = 1
    }
  }

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age        = 30
      with_state = "ARCHIVED"
    }
  }
}

resource "google_storage_bucket_iam_member" "api" {
  bucket = google_storage_bucket.documents.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${var.api_service_account_email}"
}

resource "google_storage_bucket_iam_member" "ingest" {
  bucket = google_storage_bucket.documents.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${var.ingest_service_account_email}"
}

output "bucket_name" {
  value = google_storage_bucket.documents.name
}

output "bucket_url" {
  value = google_storage_bucket.documents.url
}
