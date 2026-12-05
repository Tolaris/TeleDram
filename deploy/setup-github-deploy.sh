#!/usr/bin/env bash
# One-time, idempotent setup for keyless GitHub Actions auto-deploy to GCP Cloud Run Jobs
# using Workload Identity Federation (zero exported JSON service account keys).
#
# Prerequisites:
#   - Run ./deploy/setup-gcp.sh at least once so the Cloud Run Job and runner SA exist.
#   - Authenticate locally with `gcloud auth login` (account with IAM/WIF admin rights).
#   - Optionally authenticate `gh auth login` to automatically set GitHub Actions secrets.
#
# Required environment variables:
#   PROJECT_ID                GCP project ID
#
# Optional environment variables:
#   GITHUB_REPO               GitHub repository in owner/repo format (default: "Tolaris/TeleDram")
#   GITHUB_BRANCH             Branch allowed to deploy (default: "main")
#   REGION                    GCP region (default: "europe-west2")
#   JOB_NAME                  Cloud Run Job name (default: "teledram")
#   ARTIFACT_REPO             Artifact Registry Docker repo (default: "cloud-run-source-deploy")
#   WIF_POOL_ID               Workload Identity Pool ID (default: "github-actions")
#   WIF_PROVIDER_ID           Workload Identity Provider ID (default: "github-oidc")
#   DEPLOYER_SA_NAME          Deployer service account name (default: "teledram-deployer")
#   CONFIGURE_GITHUB_SECRETS  Set to "false" to skip automatic `gh secret set` (default: "true")

set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID to your GCP project ID}"

GITHUB_REPO="${GITHUB_REPO:-Tolaris/TeleDram}"
GITHUB_BRANCH="${GITHUB_BRANCH:-main}"
REGION="${REGION:-europe-west2}"
JOB_NAME="${JOB_NAME:-teledram}"
ARTIFACT_REPO="${ARTIFACT_REPO:-cloud-run-source-deploy}"
WIF_POOL_ID="${WIF_POOL_ID:-github-actions}"
WIF_PROVIDER_ID="${WIF_PROVIDER_ID:-github-oidc}"
DEPLOYER_SA_NAME="${DEPLOYER_SA_NAME:-teledram-deployer}"
RUNNER_SA_NAME="${RUNNER_SA_NAME:-teledram-runner}"
CONFIGURE_GITHUB_SECRETS="${CONFIGURE_GITHUB_SECRETS:-true}"

if [[ ! "${GITHUB_REPO}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  echo "Error: GITHUB_REPO must be in 'owner/repo' format, got '${GITHUB_REPO}'." >&2
  exit 1
fi

if [[ ! "${GITHUB_BRANCH}" =~ ^[A-Za-z0-9._/-]+$ ]]; then
  echo "Error: GITHUB_BRANCH contains unsupported characters: '${GITHUB_BRANCH}'." >&2
  exit 1
fi

DEPLOYER_SA_EMAIL="${DEPLOYER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
RUNNER_SA_EMAIL="${RUNNER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

echo "==> Setting active GCP project to ${PROJECT_ID}"
gcloud config set project "${PROJECT_ID}" >/dev/null

echo "==> Enabling required GCP APIs"
gcloud services enable \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  sts.googleapis.com \
  artifactregistry.googleapis.com \
  run.googleapis.com

echo "==> Verifying Cloud Run Job '${JOB_NAME}' and runtime SA '${RUNNER_SA_EMAIL}' exist"
if ! gcloud run jobs describe "${JOB_NAME}" --region "${REGION}" >/dev/null 2>&1; then
  echo "Error: Cloud Run Job '${JOB_NAME}' not found in ${REGION}. Run ./deploy/setup-gcp.sh first." >&2
  exit 1
fi
if ! gcloud iam service-accounts describe "${RUNNER_SA_EMAIL}" >/dev/null 2>&1; then
  echo "Error: Service account '${RUNNER_SA_EMAIL}' not found. Run ./deploy/setup-gcp.sh first." >&2
  exit 1
fi

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
if [[ -z "${PROJECT_NUMBER}" ]]; then
  echo "Error: Could not resolve GCP project number for '${PROJECT_ID}'." >&2
  exit 1
fi

echo "==> Ensuring Artifact Registry Docker repository '${ARTIFACT_REPO}' exists in ${REGION}"
if ! gcloud artifacts repositories describe "${ARTIFACT_REPO}" --location "${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${ARTIFACT_REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --description="TeleDram container images"
fi

echo "==> Ensuring deployer service account '${DEPLOYER_SA_EMAIL}' exists"
if ! gcloud iam service-accounts describe "${DEPLOYER_SA_EMAIL}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${DEPLOYER_SA_NAME}" \
    --display-name="TeleDram GitHub Actions Deployer"
fi

echo "==> Granting least-privilege IAM roles to '${DEPLOYER_SA_EMAIL}'"
# 1. Push images to the Artifact Registry repo only
gcloud artifacts repositories add-iam-policy-binding "${ARTIFACT_REPO}" \
  --location="${REGION}" \
  --member="serviceAccount:${DEPLOYER_SA_EMAIL}" \
  --role="roles/artifactregistry.writer" >/dev/null

# 2. Update the TeleDram Cloud Run Job only
gcloud run jobs add-iam-policy-binding "${JOB_NAME}" \
  --region="${REGION}" \
  --member="serviceAccount:${DEPLOYER_SA_EMAIL}" \
  --role="roles/run.developer" >/dev/null

# 3. Act as teledram-runner when updating the Cloud Run Job template
gcloud iam service-accounts add-iam-policy-binding "${RUNNER_SA_EMAIL}" \
  --member="serviceAccount:${DEPLOYER_SA_EMAIL}" \
  --role="roles/iam.serviceAccountUser" >/dev/null

echo "==> Ensuring Workload Identity Pool '${WIF_POOL_ID}' exists"
if ! gcloud iam workload-identity-pools describe "${WIF_POOL_ID}" --location="global" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "${WIF_POOL_ID}" \
    --location="global" \
    --display-name="GitHub Actions" \
    --description="OIDC pool for GitHub Actions deployments"
fi

ATTRIBUTE_MAPPING="google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref"
ATTRIBUTE_CONDITION="assertion.repository == '${GITHUB_REPO}' && assertion.ref == 'refs/heads/${GITHUB_BRANCH}'"

echo "==> Ensuring Workload Identity Provider '${WIF_PROVIDER_ID}' exists (restricted to ${GITHUB_REPO}@${GITHUB_BRANCH})"
if ! gcloud iam workload-identity-pools providers describe "${WIF_PROVIDER_ID}" \
  --location="global" \
  --workload-identity-pool="${WIF_POOL_ID}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "${WIF_PROVIDER_ID}" \
    --location="global" \
    --workload-identity-pool="${WIF_POOL_ID}" \
    --display-name="GitHub OIDC" \
    --issuer-uri="https://token.actions.githubusercontent.com" \
    --attribute-mapping="${ATTRIBUTE_MAPPING}" \
    --attribute-condition="${ATTRIBUTE_CONDITION}"
else
  gcloud iam workload-identity-pools providers update-oidc "${WIF_PROVIDER_ID}" \
    --location="global" \
    --workload-identity-pool="${WIF_POOL_ID}" \
    --attribute-mapping="${ATTRIBUTE_MAPPING}" \
    --attribute-condition="${ATTRIBUTE_CONDITION}"
fi

WIF_PROVIDER_NAME="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/providers/${WIF_PROVIDER_ID}"
WIF_PRINCIPAL="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${WIF_POOL_ID}/attribute.repository/${GITHUB_REPO}"

echo "==> Allowing ${GITHUB_REPO} (${GITHUB_BRANCH}) to impersonate '${DEPLOYER_SA_EMAIL}'"
gcloud iam service-accounts add-iam-policy-binding "${DEPLOYER_SA_EMAIL}" \
  --role="roles/iam.workloadIdentityUser" \
  --member="${WIF_PRINCIPAL}" >/dev/null

SECRETS_CONFIGURED="false"
if [[ "${CONFIGURE_GITHUB_SECRETS}" == "true" ]] && command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  echo "==> Setting GitHub Actions repository secrets on ${GITHUB_REPO}"
  printf '%s' "${PROJECT_ID}" | gh secret set GCP_PROJECT_ID --repo "${GITHUB_REPO}"
  printf '%s' "${WIF_PROVIDER_NAME}" | gh secret set GCP_WORKLOAD_IDENTITY_PROVIDER --repo "${GITHUB_REPO}"
  printf '%s' "${DEPLOYER_SA_EMAIL}" | gh secret set GCP_DEPLOY_SERVICE_ACCOUNT --repo "${GITHUB_REPO}"
  SECRETS_CONFIGURED="true"
fi

cat <<EOF

====================================================================
Keyless GitHub Actions deploy configured for ${GITHUB_REPO} (${GITHUB_BRANCH})!

Deployer Service Account:
  ${DEPLOYER_SA_EMAIL}

Workload Identity Provider:
  ${WIF_PROVIDER_NAME}
EOF

if [[ "${SECRETS_CONFIGURED}" == "true" ]]; then
  cat <<EOF

GitHub Actions secrets were automatically set on ${GITHUB_REPO}:
  - GCP_PROJECT_ID
  - GCP_WORKLOAD_IDENTITY_PROVIDER
  - GCP_DEPLOY_SERVICE_ACCOUNT

NEXT STEP:
  Trigger an initial deploy now (or push a commit to '${GITHUB_BRANCH}'):
    gh workflow run deploy.yml --repo "${GITHUB_REPO}" --ref "${GITHUB_BRANCH}"
====================================================================
EOF
else
  cat <<EOF

NEXT STEP:
  Add these three GitHub Actions repository secrets in
  https://github.com/${GITHUB_REPO}/settings/secrets/actions
  (Secrets mask your GCP project ID & SA email in public Actions logs):

    GCP_PROJECT_ID                 = ${PROJECT_ID}
    GCP_WORKLOAD_IDENTITY_PROVIDER = ${WIF_PROVIDER_NAME}
    GCP_DEPLOY_SERVICE_ACCOUNT     = ${DEPLOYER_SA_EMAIL}

  Or with the GitHub CLI (after 'gh auth login'):
    printf '%s' '${PROJECT_ID}' | gh secret set GCP_PROJECT_ID --repo '${GITHUB_REPO}'
    printf '%s' '${WIF_PROVIDER_NAME}' | gh secret set GCP_WORKLOAD_IDENTITY_PROVIDER --repo '${GITHUB_REPO}'
    printf '%s' '${DEPLOYER_SA_EMAIL}' | gh secret set GCP_DEPLOY_SERVICE_ACCOUNT --repo '${GITHUB_REPO}'
====================================================================
EOF
fi
