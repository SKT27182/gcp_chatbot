# Firestore Native database for chat session history.
# The FastAPI app reads/writes via the Cloud Run service account (roles/datastore.user).

variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "location" {
  description = "Firestore location (e.g. asia-south1). Use nam5/eur3 for multi-region."
  type        = string
}

variable "database_id" {
  description = "Firestore database ID. '(default)' is GCP's special default DB name — keep the parentheses."
  type        = string
  default     = "(default)"
}

# Note: google_firestore_database supports Resource Manager `tags` (tagKeys/…),
# not simple billing labels. Cost attribution for Firestore in a shared project
# is limited unless you use a dedicated database / project.

resource "google_firestore_database" "chat" {
  project     = var.project_id
  name        = var.database_id
  location_id = var.location
  type        = "FIRESTORE_NATIVE" # document DB (not Datastore mode)

  # Allow terraform destroy / make tf-destroy to remove this DB
  delete_protection_state = "DELETE_PROTECTION_DISABLED"
  deletion_policy         = "DELETE"
}

resource "google_firestore_field" "job_outbox_ttl" {
  project    = var.project_id
  database   = google_firestore_database.chat.name
  collection = "job_outbox"
  field      = "expires_at"

  ttl_config {}
}

resource "google_firestore_field" "auth_session_ttl" {
  project    = var.project_id
  database   = google_firestore_database.chat.name
  collection = "auth_sessions"
  field      = "purge_after"

  ttl_config {}
}

resource "google_firestore_field" "document_cleanup_lookup" {
  project    = var.project_id
  database   = google_firestore_database.chat.name
  collection = "documents"
  field      = "cleanup_pending"

  index_config {
    indexes {
      order       = "ASCENDING"
      query_scope = "COLLECTION_GROUP"
    }
    indexes {
      order       = "ASCENDING"
      query_scope = "COLLECTION"
    }
    indexes {
      order       = "DESCENDING"
      query_scope = "COLLECTION"
    }
  }
}

resource "google_firestore_index" "document_reconciliation" {
  project     = var.project_id
  database    = google_firestore_database.chat.name
  collection  = "documents"
  query_scope = "COLLECTION_GROUP"

  fields {
    field_path = "status"
    order      = "ASCENDING"
  }
  fields {
    field_path = "updated_at"
    order      = "ASCENDING"
  }
}

output "database_name" {
  value = google_firestore_database.chat.name
}

output "database_id" {
  value = google_firestore_database.chat.name
}

# Durable per-user library rebuild discovery after process restarts.
resource "google_firestore_field" "chunking_rebuild_lookup" {
  project    = var.project_id
  database   = google_firestore_database.chat.name
  collection = "settings"
  field      = "rebuild_pending"
  index_config {
    indexes {
      order       = "ASCENDING"
      query_scope = "COLLECTION_GROUP"
    }
    indexes {
      order       = "ASCENDING"
      query_scope = "COLLECTION"
    }
    indexes {
      order       = "DESCENDING"
      query_scope = "COLLECTION"
    }
  }
}
