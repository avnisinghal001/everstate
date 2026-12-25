#!/usr/bin/env bash
# Deploy the Everstate service (API + dashboard) to Cloud Run from source.
#
# Prerequisites (one-time, see README "Deploy"):
#   * terraform apply in terraform/ (Spanner tables, service account, IAM)
#   * a Gemini model id that exists in your Vertex AI location (EVERSTATE_LLM_MODEL)
#
# The service runs the gcp profile: Spanner is the system of record. It refuses to start with
# in-memory adapters, so a misconfiguration fails this deploy instead of silently losing data.
set -euo pipefail

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

: "${GOOGLE_CLOUD_PROJECT:?set GOOGLE_CLOUD_PROJECT}"
: "${EVERSTATE_LLM_MODEL:?set EVERSTATE_LLM_MODEL to a Gemini model id available in your project}"
: "${AUTH_ALLOWED_EMAILS:?set AUTH_ALLOWED_EMAILS (emails, domains or *); empty denies everyone}"
REGION="${GOOGLE_CLOUD_REGION:-us-central1}"
SERVICE_ACCOUNT="${SERVICE_ACCOUNT:-everstate-console-sa@${GOOGLE_CLOUD_PROJECT}.iam.gserviceaccount.com}"
CACHE="none"
if [ -n "${EVERSTATE_REDIS_URL:-}" ]; then CACHE="redis"; fi

ENV_VARS=(
  "EVERSTATE_PROFILE=gcp"
  "EVERSTATE_CACHE=${CACHE}"
  "EVERSTATE_REDIS_URL=${EVERSTATE_REDIS_URL:-}"
  "EVERSTATE_LLM_MODEL=${EVERSTATE_LLM_MODEL}"
  "EVERSTATE_EMBED_DIMENSIONS=${EVERSTATE_EMBED_DIMENSIONS:-768}"
  "EVERSTATE_ORG_DOMAINS=${EVERSTATE_ORG_DOMAINS:-}"
  "EVERSTATE_ADMINS=${EVERSTATE_ADMINS:-}"
  "GOOGLE_CLOUD_PROJECT=${GOOGLE_CLOUD_PROJECT}"
  "SPANNER_INSTANCE=${SPANNER_INSTANCE:-everstate-spanner}"
  "SPANNER_DATABASE=${SPANNER_DATABASE:-everstate_memory}"
  "AUTH_ALLOWED_EMAILS=${AUTH_ALLOWED_EMAILS}"
  "AUTH_IAP_AUDIENCE=${AUTH_IAP_AUDIENCE:-}"
  "FIREBASE_API_KEY=${FIREBASE_API_KEY:-}"
  "FIREBASE_AUTH_DOMAIN=${FIREBASE_AUTH_DOMAIN:-}"
  "FIREBASE_PROJECT_ID=${FIREBASE_PROJECT_ID:-${GOOGLE_CLOUD_PROJECT}}"
  "FIREBASE_APP_ID=${FIREBASE_APP_ID:-}"
  "FIREBASE_MESSAGING_SENDER_ID=${FIREBASE_MESSAGING_SENDER_ID:-}"
  "FIREBASE_STORAGE_BUCKET=${FIREBASE_STORAGE_BUCKET:-}"
)
# gcloud alternate-delimiter syntax (^|^k=v|k=v): values such as email lists contain commas.
IFS='|'; JOINED="^|^${ENV_VARS[*]}"; unset IFS

echo "Deploying everstate-console to ${GOOGLE_CLOUD_PROJECT}/${REGION} (profile gcp, cache ${CACHE})"
gcloud run deploy everstate-console \
  --project="${GOOGLE_CLOUD_PROJECT}" \
  --region="${REGION}" \
  --service-account="${SERVICE_ACCOUNT}" \
  --source=. \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances="${MAX_INSTANCES:-4}" \
  --set-env-vars="${JOINED}" \
  --quiet
