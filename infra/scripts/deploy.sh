#!/bin/bash
set -euo pipefail

# DocMind Zero-Manual-Build Deployment Script (GHCR Pull + Auto-Rollback)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${PROJECT_ROOT}"

LOCK_FILE="/tmp/docmind-deploy.lock"
exec 9>"${LOCK_FILE}"
if ! flock -n 9; then
    echo "[ERROR] Another deployment is already running on this server. Exiting."
    exit 1
fi

LOCAL_BUILD=false
for arg in "$@"; do
    case "${arg}" in
        --local-build) LOCAL_BUILD=true ;;
        *) echo "[WARNING] Unknown argument: ${arg}" ;;
    esac
done

COMPOSE_FILE="${COMPOSE_FILE:-infra/compose.yaml}"
DOCMIND_BACKEND_IMAGE="${DOCMIND_BACKEND_IMAGE:-ghcr.io/nyxus-git/docmind-backend}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
export DOCMIND_BACKEND_IMAGE IMAGE_TAG

if [ ! -f "${COMPOSE_FILE}" ]; then
    echo "[ERROR] Compose file '${COMPOSE_FILE}' not found in ${PROJECT_ROOT}."
    exit 1
fi

# Determine readiness URL based on compose topology (compose.bluehost.yaml exposes 127.0.0.1:8001)
if [ -z "${HEALTH_URL:-}" ]; then
    if [[ "${COMPOSE_FILE}" == *"bluehost"* ]]; then
        HEALTH_URL="http://127.0.0.1:8001/health/ready"
    else
        HEALTH_URL="http://127.0.0.1:8000/health/ready"
    fi
fi

echo "[INFO] Deploying DocMind in ${PROJECT_ROOT}"
echo "[INFO] Compose: ${COMPOSE_FILE} | Image: ${DOCMIND_BACKEND_IMAGE}:${IMAGE_TAG} | Health: ${HEALTH_URL}"

if [ ! -f "${PROJECT_ROOT}/.env" ]; then
    if [ -f "${PROJECT_ROOT}/.env.production" ]; then
        cp "${PROJECT_ROOT}/.env.production" "${PROJECT_ROOT}/.env"
        echo "[INFO] Copied .env.production to .env"
    elif [ -f "${PROJECT_ROOT}/backend/.env" ]; then
        cp "${PROJECT_ROOT}/backend/.env" "${PROJECT_ROOT}/.env"
        echo "[INFO] Synced backend/.env to ${PROJECT_ROOT}/.env"
    else
        echo "[WARNING] .env file not found in ${PROJECT_ROOT}; ensure production variables are configured."
    fi
fi

# Capture previous running API image ID for automatic rollback if healthcheck fails
PREV_IMAGE_ID=""
API_CID=$(docker compose -f "${COMPOSE_FILE}" ps -q api 2>/dev/null || true)
if [ -n "${API_CID}" ]; then
    PREV_IMAGE_ID=$(docker inspect --format='{{.Image}}' "${API_CID}" 2>/dev/null || true)
    echo "[INFO] Recorded rollback image ID: ${PREV_IMAGE_ID:-none}"
fi

# Authenticate to GitHub Container Registry when credentials are provided
if [ -n "${GHCR_TOKEN:-}" ] && [ -n "${GHCR_USER:-}" ]; then
    echo "[INFO] Logging into ghcr.io as ${GHCR_USER}..."
    printf '%s' "${GHCR_TOKEN}" | docker login ghcr.io -u "${GHCR_USER}" --password-stdin
fi

# Ensure PostgreSQL service is running & healthy first
echo "[INFO] Ensuring Postgres service is running..."
docker compose -f "${COMPOSE_FILE}" up -d postgres

# Acquire backend image (pull pre-built GHCR image in CI/production; optional --local-build for offline dev)
if [ "${LOCAL_BUILD}" = true ]; then
    echo "[INFO] Building backend & worker images locally..."
    docker compose -f "${COMPOSE_FILE}" build api worker
else
    echo "[INFO] Pulling ${DOCMIND_BACKEND_IMAGE}:${IMAGE_TAG} from registry..."
    if ! docker compose -f "${COMPOSE_FILE}" pull api worker; then
        echo "[WARNING] Registry pull failed; falling back to local build..."
        docker compose -f "${COMPOSE_FILE}" build api worker
        LOCAL_BUILD=true
    fi
fi

# Apply idempotent database migrations using the new image before switching traffic
echo "[INFO] Executing database migrations..."
if [ "${LOCAL_BUILD}" = true ]; then
    docker compose -f "${COMPOSE_FILE}" run --rm api python -m app.db.migrate
else
    docker compose -f "${COMPOSE_FILE}" run --rm --no-build api python -m app.db.migrate
fi

# Restart services cleanly (include caddy only when defined in the selected compose file)
SERVICES_TO_START=("api" "worker")
if docker compose -f "${COMPOSE_FILE}" config --services | grep -qx "caddy"; then
    SERVICES_TO_START+=("caddy")
fi

echo "[INFO] Starting services: ${SERVICES_TO_START[*]}..."
if [ "${LOCAL_BUILD}" = true ]; then
    docker compose -f "${COMPOSE_FILE}" up -d --remove-orphans "${SERVICES_TO_START[@]}"
else
    docker compose -f "${COMPOSE_FILE}" up -d --no-build --remove-orphans "${SERVICES_TO_START[@]}"
fi

rollback_deployment() {
    if [ -n "${PREV_IMAGE_ID}" ]; then
        echo "[ROLLBACK] Restoring previous image ${PREV_IMAGE_ID}..."
        docker tag "${PREV_IMAGE_ID}" "${DOCMIND_BACKEND_IMAGE}:rollback"
        IMAGE_TAG="rollback" docker compose -f "${COMPOSE_FILE}" up -d --no-build "${SERVICES_TO_START[@]}" || true
        echo "[ROLLBACK] Previous image restored."
    else
        echo "[ROLLBACK] No previous image ID recorded; skipping rollback."
    fi
}

# Verify API readiness endpoint + worker process liveness
echo "[INFO] Probing readiness endpoint (${HEALTH_URL})..."
MAX_RETRIES=15
RETRY_COUNT=0
STATUS_CODE="000"
HEALTH_BODY=""

until [ "${RETRY_COUNT}" -ge "${MAX_RETRIES}" ]; do
    HEALTH_BODY=$(curl -sS -w "\n%{http_code}" "${HEALTH_URL}" 2>/dev/null || printf "\n000")
    STATUS_CODE=$(echo "${HEALTH_BODY}" | tail -n 1)
    if [ "${STATUS_CODE}" = "200" ]; then
        echo "[SUCCESS] Readiness probe passed (HTTP 200):"
        echo "${HEALTH_BODY}" | sed '$d'
        break
    fi
    RETRY_COUNT=$((RETRY_COUNT + 1))
    echo "[WAIT] Probe attempt ${RETRY_COUNT}/${MAX_RETRIES} returned HTTP ${STATUS_CODE}. Retrying in 3s..."
    sleep 3
done

if [ "${STATUS_CODE}" != "200" ]; then
    echo "[CRITICAL] Deployment failed readiness check (HTTP ${STATUS_CODE})."
    docker compose -f "${COMPOSE_FILE}" logs --tail=60 api || true
    rollback_deployment
    exit 1
fi

WORKER_CID=$(docker compose -f "${COMPOSE_FILE}" ps -q worker 2>/dev/null || true)
WORKER_STATE=$( [ -n "${WORKER_CID}" ] && docker inspect --format='{{.State.Status}}' "${WORKER_CID}" 2>/dev/null || echo "missing" )
if [ "${WORKER_STATE}" != "running" ]; then
    echo "[CRITICAL] Worker container state is '${WORKER_STATE}' instead of 'running'."
    docker compose -f "${COMPOSE_FILE}" logs --tail=60 worker || true
    rollback_deployment
    exit 1
fi

echo "[INFO] Pruning old unused Docker images..."
docker image prune -f >/dev/null 2>&1 || true

echo "[SUCCESS] DocMind deployed and verified healthy (API + Worker running)."
