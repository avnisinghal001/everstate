# The Everstate service: API, dashboard and agent endpoints in one stateless Cloud Run service.
# (The former interview/recall agent services were removed: agents now call this API.)
resource "google_cloud_run_v2_service" "ui_service" {
  name     = "everstate-console"
  location = var.region
  project  = var.project_id

  template {
    service_account = google_service_account.ui_sa.email

    # All state lives in Spanner (and optional Redis cache), so instances are interchangeable.
    scaling {
      min_instance_count = 0
      max_instance_count = var.max_instances
    }

    containers {
      image = var.container_image
      ports {
        container_port = 8080
      }
      resources {
        cpu_idle = true
      }

      # Terraform owns configuration. The service refuses to start on Cloud Run with in-memory
      # or stand-in adapters, so a missing profile fails the deploy instead of losing data.
      dynamic "env" {
        for_each = {
          EVERSTATE_PROFILE            = "gcp"
          EVERSTATE_CACHE              = var.redis_url == "" ? "none" : "redis"
          EVERSTATE_REDIS_URL          = var.redis_url
          EVERSTATE_EMBED_DIMENSIONS   = tostring(var.embed_dimensions)
          EVERSTATE_LLM_MODEL          = var.model_name
          EVERSTATE_ORG_DOMAINS        = var.org_domains
          EVERSTATE_ADMINS             = var.admins
          GOOGLE_CLOUD_PROJECT         = var.project_id
          GOOGLE_CLOUD_REGION          = var.region
          SPANNER_INSTANCE             = var.spanner_instance_id
          SPANNER_DATABASE             = var.spanner_database_id
          AUTH_ALLOWED_EMAILS          = var.allowed_email_domains
          AUTH_IAP_AUDIENCE            = var.iap_enabled ? var.iap_expected_audience : ""
          FIREBASE_API_KEY             = var.firebase_api_key
          FIREBASE_AUTH_DOMAIN         = var.firebase_auth_domain
          FIREBASE_PROJECT_ID          = var.firebase_project_id
          FIREBASE_STORAGE_BUCKET      = var.firebase_storage_bucket
          FIREBASE_MESSAGING_SENDER_ID = var.firebase_messaging_sender_id
          FIREBASE_APP_ID              = var.firebase_app_id
        }
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  # The image is rolled out by scripts/deploy_cloud_run_source.sh; everything else is owned here.
  lifecycle {
    ignore_changes = [
      client,
      client_version,
      build_config,
      template[0].containers[0].image,
      template[0].containers[0].name,
    ]
  }
}

# Public ingress: authentication is enforced by the application (Firebase session / API keys / IAP).
resource "google_cloud_run_service_iam_binding" "ui_service_public" {
  location = google_cloud_run_v2_service.ui_service.location
  project  = google_cloud_run_v2_service.ui_service.project
  service  = google_cloud_run_v2_service.ui_service.name
  role     = "roles/run.invoker"
  members  = ["allUsers"]
}

# Sign-in redirect hosts for Google Identity Platform / Firebase Auth. Adds only this service's host
# on create and removes only it on destroy (scripts/authorized-domains.sh).
locals {
  sign_in_hosts = {
    ui_service = [for u in google_cloud_run_v2_service.ui_service.urls : trimsuffix(trimprefix(u, "https://"), "/")]
  }
}

resource "terraform_data" "authorized_domains" {
  for_each = local.sign_in_hosts

  triggers_replace = {
    project = var.project_id
    hosts   = join(" ", sort(each.value))
  }

  provisioner "local-exec" {
    command = "${path.module}/scripts/authorized-domains.sh add ${self.triggers_replace.project} ${self.triggers_replace.hosts}"
  }

  provisioner "local-exec" {
    when       = destroy
    on_failure = continue
    command    = "[ -x ${path.module}/scripts/authorized-domains.sh ] && ${path.module}/scripts/authorized-domains.sh remove ${self.triggers_replace.project} ${self.triggers_replace.hosts}"
  }

  depends_on = [google_project_service.required_apis]
}
