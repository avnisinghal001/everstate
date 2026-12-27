# Legacy shared Service Account for Cloud Run ADK Agent Services.
# No Cloud Run service runs as this account any more: each service has its own dedicated,
# least-privilege account below. Kept (never deleted) so that existing references and audit history
# stay valid; it holds no project-level roles.
resource "google_service_account" "agent_sa" {
  account_id   = "everstate-shared-sa"
  display_name = "Google ADK 2.0 Cloud Run Agent Service Account"
  project      = var.project_id

  depends_on = [google_project_service.required_apis]
}

# Grant Service Account Token Creator on itself so ADC IAM Credentials API can mint OIDC tokens
resource "google_service_account_iam_member" "agent_sa_token_creator" {
  service_account_id = google_service_account.agent_sa.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.agent_sa.email}"
}

# ---------------------------------------------------------------------------------------------
# Dedicated per-service accounts (one runtime identity per Cloud Run service).
# On Cloud Run, OIDC tokens for service-to-service calls come from the metadata server
# (google.oauth2.id_token.fetch_id_token), so no Token Creator grant is needed.
# ---------------------------------------------------------------------------------------------

resource "google_service_account" "ui_sa" {
  account_id   = "everstate-console-sa"
  display_name = "Everstate everstate-console runtime"
  project      = var.project_id

  depends_on = [google_project_service.required_apis]
}

locals {
  # Project-level roles for the single service identity:
  # - aiplatform.user: Vertex AI embeddings and Gemini
  # - cloudtrace.agent / monitoring.metricWriter: traces and Spanner client metrics
  # - firebaseauth.admin: mint Firebase session cookies (createSessionCookie) and check
  #   disabled/revoked accounts (accounts:lookup), both via ADC
  es_project_roles = {
    "ui-aiplatform"   = { sa = google_service_account.ui_sa.email, role = "roles/aiplatform.user" }
    "ui-cloudtrace"   = { sa = google_service_account.ui_sa.email, role = "roles/cloudtrace.agent" }
    "ui-firebaseauth" = { sa = google_service_account.ui_sa.email, role = "roles/firebaseauth.admin" }
    "ui-metricwriter" = { sa = google_service_account.ui_sa.email, role = "roles/monitoring.metricWriter" }
  }
}

resource "google_project_iam_member" "es_project_roles" {
  for_each = local.es_project_roles

  project = var.project_id
  role    = each.value.role
  member  = "serviceAccount:${each.value.sa}"
}

# Spanner: database-scoped access for the Everstate service only.
resource "google_spanner_database_iam_member" "memory_db_users" {
  for_each = {
    ui = google_service_account.ui_sa.email
  }

  project  = var.project_id
  instance = google_spanner_instance.adk_instance.name
  database = google_spanner_database.adk_database.name
  role     = "roles/spanner.databaseUser"
  member   = "serviceAccount:${each.value}"
}
