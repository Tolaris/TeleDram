#!/usr/bin/env bash
# Idempotent GCP provisioning and deployment script for TeleDram
# (Cloud Run Jobs + Cloud Scheduler + Secret Manager in europe-west2).
#
# Required environment variables:
#   PROJECT_ID           GCP project ID
#   GOOGLE_SHEET_ID      Google Spreadsheet ID (never committed to Git)
#   TELEGRAM_CHANNEL_ID  Target Telegram channel ID (@username or -100...)
#
# Optional environment variables:
#   TELEGRAM_BOT_TOKEN        Telegram bot token (required on first run, or when ROTATE_SECRET=true)
#   ROTATE_SECRET             Set to "true" to add a new Secret Manager version when the secret exists
#   TELEGRAM_TEST_CHANNEL_ID  Optional separate channel/group used when TELEDRAM_ENV=test
#   TELEGRAM_THREAD_ID        Optional Telegram forum topic ID (message_thread_id) for prod
#   TELEGRAM_TEST_THREAD_ID   Optional Telegram forum topic ID used when TELEDRAM_ENV=test
#   TELEGRAM_LOG_CHANNEL_ID   Optional separate channel/group ID for compact prod daily log
#   TELEGRAM_LOG_THREAD_ID    Optional forum topic ID for compact prod daily log
#   TELEGRAM_TEST_LOG_CHANNEL_ID  Optional separate chat ID for compact test daily log
#   TELEGRAM_TEST_LOG_THREAD_ID   Optional forum topic ID for compact test daily log
#   TELEDRAM_ENV              Initial mode: "test" (default, reads "Day Test") or "prod" ("Day")
#   TELEDRAM_REMOVE_SPOILERS  Remove previous day's spoilers when posting ("true"/"false", default: "false")
#   FACT_SEED                 Deterministic shuffle seed (default: "teledram-v1")
#   REGION                    GCP region (default: "europe-west2")
#   JOB_NAME                  Cloud Run Job name (default: "teledram")

set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID to your GCP project ID}"
: "${GOOGLE_SHEET_ID:?Set GOOGLE_SHEET_ID to your Google Spreadsheet ID}"
: "${TELEGRAM_CHANNEL_ID:?Set TELEGRAM_CHANNEL_ID to your Telegram channel ID}"

REGION="${REGION:-europe-west2}"
JOB_NAME="${JOB_NAME:-teledram}"
SCHEDULER_NAME="${SCHEDULER_NAME:-teledram-daily}"
SECRET_NAME="${SECRET_NAME:-teledram-bot-token}"
ROTATE_SECRET="${ROTATE_SECRET:-false}"
TELEDRAM_ENV="${TELEDRAM_ENV:-test}"
TELEDRAM_REMOVE_SPOILERS="${TELEDRAM_REMOVE_SPOILERS:-false}"
FACT_SEED="${FACT_SEED:-teledram-v1}"

RUNNER_SA_NAME="teledram-runner"
RUNNER_SA_EMAIL="${RUNNER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

SCHEDULER_SA_NAME="teledram-scheduler"
SCHEDULER_SA_EMAIL="${SCHEDULER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

ENV_VARS_FILE=""
cleanup() {
  if [[ -n "${ENV_VARS_FILE}" && -f "${ENV_VARS_FILE}" ]]; then
    rm -f "${ENV_VARS_FILE}"
  fi
}
trap cleanup EXIT

yaml_quote() {
  local val="$1"
  if [[ "${val}" == *$'\n'* || "${val}" == *$'\r'* ]]; then
    echo "Error: environment variable values must not contain newlines." >&2
    exit 1
  fi
  printf "'%s'" "${val//\'/\'\'}"
}

echo "==> Setting active GCP project to ${PROJECT_ID}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> Enabling required GCP APIs"
gcloud services enable \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  secretmanager.googleapis.com \
  sheets.googleapis.com \
  logging.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com

echo "==> Ensuring service accounts exist"
if ! gcloud iam service-accounts describe "${RUNNER_SA_EMAIL}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${RUNNER_SA_NAME}" \
    --display-name="TeleDram Cloud Run Job Runner"
fi

if ! gcloud iam service-accounts describe "${SCHEDULER_SA_EMAIL}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${SCHEDULER_SA_NAME}" \
    --display-name="TeleDram Cloud Scheduler Invoker"
fi

echo "==> Ensuring Secret Manager secret '${SECRET_NAME}' exists"
if ! gcloud secrets describe "${SECRET_NAME}" >/dev/null 2>&1; then
  : "${TELEGRAM_BOT_TOKEN:?Set TELEGRAM_BOT_TOKEN on first run to populate Secret Manager}"
  printf '%s' "${TELEGRAM_BOT_TOKEN}" | gcloud secrets create "${SECRET_NAME}" \
    --replication-policy="automatic" \
    --data-file=-
elif [[ "${ROTATE_SECRET}" == "true" || "${ROTATE_SECRET}" == "1" ]]; then
  : "${TELEGRAM_BOT_TOKEN:?Set TELEGRAM_BOT_TOKEN when ROTATE_SECRET=true}"
  echo "==> Adding new secret version to '${SECRET_NAME}'"
  printf '%s' "${TELEGRAM_BOT_TOKEN}" | gcloud secrets versions add "${SECRET_NAME}" \
    --data-file=-
else
  echo "==> Secret '${SECRET_NAME}' already exists (skipping version add; set ROTATE_SECRET=true to rotate)"
fi

echo "==> Granting '${RUNNER_SA_EMAIL}' access to secret '${SECRET_NAME}'"
gcloud secrets add-iam-policy-binding "${SECRET_NAME}" \
  --member="serviceAccount:${RUNNER_SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor" >/dev/null

echo "==> Granting '${RUNNER_SA_EMAIL}' Cloud Logging read access for previous log lookup"
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${RUNNER_SA_EMAIL}" \
  --role="roles/logging.viewer" \
  --condition=None >/dev/null

ENV_VARS_FILE="$(mktemp)"
chmod 600 "${ENV_VARS_FILE}"
{
  printf 'GCP_PROJECT_ID: %s\n' "$(yaml_quote "${PROJECT_ID}")"
  printf 'TELEDRAM_ENV: %s\n' "$(yaml_quote "${TELEDRAM_ENV}")"
  printf 'TELEDRAM_REMOVE_SPOILERS: %s\n' "$(yaml_quote "${TELEDRAM_REMOVE_SPOILERS}")"
  printf 'GOOGLE_SHEET_ID: %s\n' "$(yaml_quote "${GOOGLE_SHEET_ID}")"
  printf 'TELEGRAM_CHANNEL_ID: %s\n' "$(yaml_quote "${TELEGRAM_CHANNEL_ID}")"
  printf 'FACT_SEED: %s\n' "$(yaml_quote "${FACT_SEED}")"
  if [[ -n "${TELEGRAM_TEST_CHANNEL_ID:-}" ]]; then
    printf 'TELEGRAM_TEST_CHANNEL_ID: %s\n' "$(yaml_quote "${TELEGRAM_TEST_CHANNEL_ID}")"
  fi
  if [[ -n "${TELEGRAM_THREAD_ID:-}" ]]; then
    printf 'TELEGRAM_THREAD_ID: %s\n' "$(yaml_quote "${TELEGRAM_THREAD_ID}")"
  fi
  if [[ -n "${TELEGRAM_TEST_THREAD_ID:-}" ]]; then
    printf 'TELEGRAM_TEST_THREAD_ID: %s\n' "$(yaml_quote "${TELEGRAM_TEST_THREAD_ID}")"
  fi
  if [[ -n "${TELEGRAM_LOG_CHANNEL_ID:-}" ]]; then
    printf 'TELEGRAM_LOG_CHANNEL_ID: %s\n' "$(yaml_quote "${TELEGRAM_LOG_CHANNEL_ID}")"
  fi
  if [[ -n "${TELEGRAM_LOG_THREAD_ID:-}" ]]; then
    printf 'TELEGRAM_LOG_THREAD_ID: %s\n' "$(yaml_quote "${TELEGRAM_LOG_THREAD_ID}")"
  fi
  if [[ -n "${TELEGRAM_TEST_LOG_CHANNEL_ID:-}" ]]; then
    printf 'TELEGRAM_TEST_LOG_CHANNEL_ID: %s\n' "$(yaml_quote "${TELEGRAM_TEST_LOG_CHANNEL_ID}")"
  fi
  if [[ -n "${TELEGRAM_TEST_LOG_THREAD_ID:-}" ]]; then
    printf 'TELEGRAM_TEST_LOG_THREAD_ID: %s\n' "$(yaml_quote "${TELEGRAM_TEST_LOG_THREAD_ID}")"
  fi
} > "${ENV_VARS_FILE}"

echo "==> Building and deploying Cloud Run Job '${JOB_NAME}' in ${REGION} (env=${TELEDRAM_ENV})"
gcloud run jobs deploy "${JOB_NAME}" \
  --source "${REPO_ROOT}" \
  --region "${REGION}" \
  --service-account "${RUNNER_SA_EMAIL}" \
  --set-secrets "TELEGRAM_BOT_TOKEN=${SECRET_NAME}:latest" \
  --env-vars-file "${ENV_VARS_FILE}" \
  --memory 512Mi \
  --cpu 1 \
  --max-retries 0 \
  --task-timeout 60s

echo "==> Granting '${SCHEDULER_SA_EMAIL}' permission to invoke '${JOB_NAME}'"
gcloud run jobs add-iam-policy-binding "${JOB_NAME}" \
  --region "${REGION}" \
  --member="serviceAccount:${SCHEDULER_SA_EMAIL}" \
  --role="roles/run.invoker" >/dev/null

JOB_RUN_URI="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/${JOB_NAME}:run"

echo "==> Creating or updating Cloud Scheduler job '${SCHEDULER_NAME}' (21:00 Europe/London, Dec 1-25)"
if gcloud scheduler jobs describe "${SCHEDULER_NAME}" --location "${REGION}" >/dev/null 2>&1; then
  gcloud scheduler jobs update http "${SCHEDULER_NAME}" \
    --location "${REGION}" \
    --schedule "0 21 1-25 12 *" \
    --time-zone "Europe/London" \
    --uri "${JOB_RUN_URI}" \
    --http-method POST \
    --oauth-service-account-email "${SCHEDULER_SA_EMAIL}" \
    --max-retry-attempts 0
else
  gcloud scheduler jobs create http "${SCHEDULER_NAME}" \
    --location "${REGION}" \
    --schedule "0 21 1-25 12 *" \
    --time-zone "Europe/London" \
    --uri "${JOB_RUN_URI}" \
    --http-method POST \
    --oauth-service-account-email "${SCHEDULER_SA_EMAIL}" \
    --max-retry-attempts 0
fi

cat <<EOF

====================================================================
TeleDram deployed successfully!

NEXT STEPS:
1. Share your Google Sheet (Viewer / read-only) with:
     ${RUNNER_SA_EMAIL}

2. Run a live on-demand test for December 12 (reads "Day Test"):
     gcloud run jobs execute ${JOB_NAME} \\
       --region ${REGION} \\
       --update-env-vars "TELEDRAM_ENV=test,TELEDRAM_TEST_DATE=12 Dec" \\
       --wait

3. Switch to production ("Day" tab) when ready for December 1:
     gcloud run jobs update ${JOB_NAME} \\
       --region ${REGION} \\
       --update-env-vars "TELEDRAM_ENV=prod"
====================================================================
EOF
