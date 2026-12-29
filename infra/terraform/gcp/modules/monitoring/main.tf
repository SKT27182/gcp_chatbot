# Baseline production guardrails for Cloud Run, Pub/Sub, and project spend.

variable "project_id" {
  description = "GCP project monitored by these policies"
  type        = string
}

variable "notification_email" {
  description = "Alert email; empty leaves policies without a notification channel"
  type        = string
  default     = ""
}

variable "billing_account_id" {
  description = "Billing account used for the budget; empty disables budget creation"
  type        = string
  default     = ""
}

variable "monthly_budget_units" {
  description = "Monthly budget in whole USD units"
  type        = number
  default     = 20
}

variable "cloud_run_service_regex" {
  type = string
}

variable "pubsub_subscription_regex" {
  type = string
}

data "google_project" "current" {
  project_id = var.project_id
}

resource "google_monitoring_notification_channel" "email" {
  count = var.notification_email != "" ? 1 : 0

  project      = var.project_id
  display_name = "Chatbot operations email"
  type         = "email"
  labels = {
    email_address = var.notification_email
  }
}

resource "google_monitoring_alert_policy" "cloud_run_5xx" {
  project      = var.project_id
  display_name = "Chatbot Cloud Run 5xx responses"
  combiner     = "OR"

  conditions {
    display_name = "Any Cloud Run 5xx response"
    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND metric.type = \"run.googleapis.com/request_count\" AND metric.label.\"response_code_class\" = \"5xx\" AND resource.label.\"service_name\" = monitoring.regex.full_match(\"${var.cloud_run_service_regex}\")"
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_RATE"
      }
    }
  }

  notification_channels = var.notification_email != "" ? [
    google_monitoring_notification_channel.email[0].name
  ] : []
}

resource "google_monitoring_alert_policy" "pubsub_dlq_depth" {
  project      = var.project_id
  display_name = "Chatbot Pub/Sub DLQ undelivered messages"
  combiner     = "OR"

  conditions {
    display_name = "DLQ has undelivered messages"
    condition_threshold {
      filter          = "resource.type = \"pubsub_subscription\" AND metric.type = \"pubsub.googleapis.com/subscription/num_undelivered_messages\" AND resource.label.\"subscription_id\" = monitoring.regex.full_match(\"${var.pubsub_subscription_regex}\")"
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "300s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  }

  notification_channels = var.notification_email != "" ? [
    google_monitoring_notification_channel.email[0].name
  ] : []
}

resource "google_monitoring_alert_policy" "pubsub_unacked_age" {
  project      = var.project_id
  display_name = "Chatbot Pub/Sub oldest unacked message"
  combiner     = "OR"

  conditions {
    display_name = "Oldest unacked message exceeds 10 minutes"
    condition_threshold {
      filter          = "resource.type = \"pubsub_subscription\" AND metric.type = \"pubsub.googleapis.com/subscription/oldest_unacked_message_age\" AND resource.label.\"subscription_id\" = monitoring.regex.full_match(\"${var.pubsub_subscription_regex}\")"
      comparison      = "COMPARISON_GT"
      threshold_value = 600
      duration        = "300s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  }

  notification_channels = var.notification_email != "" ? [
    google_monitoring_notification_channel.email[0].name
  ] : []
}

resource "google_billing_budget" "monthly" {
  count = var.billing_account_id != "" ? 1 : 0

  billing_account = var.billing_account_id
  display_name    = "Chatbot monthly budget"

  budget_filter {
    projects = ["projects/${data.google_project.current.number}"]
  }

  amount {
    specified_amount {
      currency_code = "USD"
      units         = tostring(var.monthly_budget_units)
    }
  }

  threshold_rules {
    threshold_percent = 0.5
  }

  threshold_rules {
    threshold_percent = 0.9
  }

  threshold_rules {
    threshold_percent = 1.0
  }
}
