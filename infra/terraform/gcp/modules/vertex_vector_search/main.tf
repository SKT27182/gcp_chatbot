# Vertex AI Vector Search — STREAM_UPDATE index + public endpoint + one replica.
# Default count is 0 in the env director: a deployed index bills continuously (~$70/month).

variable "project_id" {
  type = string
}

variable "location" {
  description = "Matching Engine region (often us-central1 even when Cloud Run is elsewhere)"
  type        = string
}

variable "index_display_name" {
  type    = string
  default = "chatbot-rag"
}

variable "dimensions" {
  type    = number
  default = 768
}

variable "contents_delta_uri" {
  description = "GCS URI used only for initial index create (can be an empty prefix)"
  type        = string
}

variable "labels" {
  type    = map(string)
  default = {}
}

variable "machine_type" {
  type    = string
  default = "e2-standard-2"
}

resource "google_vertex_ai_index" "rag" {
  project      = var.project_id
  region       = var.location
  display_name = var.index_display_name
  description  = "Chatbot RAG STREAM_UPDATE index (Gemini Embedding 2, 768-d)"
  labels       = var.labels

  metadata {
    contents_delta_uri = var.contents_delta_uri
    config {
      dimensions                  = var.dimensions
      approximate_neighbors_count = 10
      distance_measure_type       = "COSINE_DISTANCE"
      shard_size                  = "SHARD_SIZE_SMALL"
      algorithm_config {
        tree_ah_config {
          leaf_node_embedding_count    = 500
          leaf_nodes_to_search_percent = 7
        }
      }
    }
  }

  index_update_method = "STREAM_UPDATE"

  timeouts {
    create = "2h"
    update = "2h"
    delete = "2h"
  }
}

resource "google_vertex_ai_index_endpoint" "rag" {
  project      = var.project_id
  region       = var.location
  display_name = "${var.index_display_name}-endpoint"
  # Vertex public endpoint is an explicit cost/complexity trade-off for this
  # learning project: no VPC/Private Service Connect. Do not assume this is the
  # production shape — record a private endpoint before exposing this app beyond
  # a personal GCP project.
  labels                  = var.labels
  public_endpoint_enabled = true

  timeouts {
    create = "2h"
    delete = "2h"
  }
}

resource "google_vertex_ai_index_endpoint_deployed_index" "rag" {
  index_endpoint    = google_vertex_ai_index_endpoint.rag.id
  index             = google_vertex_ai_index.rag.id
  deployed_index_id = "chatbot_rag"
  display_name      = "chatbot-rag"
  dedicated_resources {
    machine_spec {
      machine_type = var.machine_type
    }
    min_replica_count = 1
    max_replica_count = 1
  }

  timeouts {
    create = "2h"
    update = "2h"
    delete = "2h"
  }
}

output "index_id" {
  value = google_vertex_ai_index.rag.id
}

output "index_endpoint_id" {
  value = google_vertex_ai_index_endpoint.rag.id
}

output "deployed_index_id" {
  value = google_vertex_ai_index_endpoint_deployed_index.rag.deployed_index_id
}

output "public_endpoint_domain" {
  value = try(google_vertex_ai_index_endpoint.rag.public_endpoint_domain_name, "")
}
