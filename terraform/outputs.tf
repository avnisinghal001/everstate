output "project_id" {
  description = "Google Cloud Project ID"
  value       = var.project_id
}

output "model_name" {
  description = "Gemini model configured for chat and consolidation"
  value       = var.model_name
}

output "ui_service_url" {
  description = "Everstate service URL (dashboard + API)"
  value       = google_cloud_run_v2_service.ui_service.uri
}

output "bigquery_dataset_id" {
  description = "Legacy BigQuery telemetry dataset (retained, unused by the service)"
  value       = google_bigquery_dataset.agent_telemetry.dataset_id
}

output "spanner_database_path" {
  description = "Google Cloud Spanner database resource path"
  value       = google_spanner_database.adk_database.name
}
