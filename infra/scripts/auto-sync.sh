#!/bin/bash
set -euo pipefail

# Optional Pull-Mode Auto-Sync Script for Bluehost VPS (no inbound SSH needed).
# Run via systemd timer (infra/systemd/docmind-autosync.timer) or cron every 2 minutes.
# Triggers deployment ONLY when origin/main advances or a newer GHCR image digest is published.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${PROJECT_ROOT}"

export COMPOSE_FILE="${COMPOSE_FILE:-infra/compose.yaml}"
export DOCMIND_BACKEND_IMAGE="${DOCMIND_BACKEND_IMAGE:-ghcr.io/nyxus-git/docmind-backend}"
export IMAGE_TAG="${IMAGE_TAG:-latest}"

# Load optional GHCR_TOKEN / GHCR_USER / COMPOSE_FILE overrides if present in .env
if [ -f "${PROJECT_ROOT}/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "${PROJECT_ROOT}/.env"
    set +a
fi

git fetch origin main --quiet
LOCAL_SHA=$(git rev-parse HEAD)
REMOTE_SHA=$(git rev-parse origin/main)

DEPLOY_NEEDED=false
if [ "${LOCAL_SHA}" != "${REMOTE_SHA}" ]; then
    echo "[AUTOSYNC] New git commit detected on origin/main (${LOCAL_SHA:0:7} -> ${REMOTE_SHA:0:7})."
    git reset --hard origin/main
    export IMAGE_TAG="sha-${REMOTE_SHA:0:7}"
    DEPLOY_NEEDED=true
else
    # Also check if :latest registry image changed independently
    if [ -n "${GHCR_TOKEN:-}" ] && [ -n "${GHCR_USER:-}" ]; then
        printf '%s' "${GHCR_TOKEN}" | docker login ghcr.io -u "${GHCR_USER}" --password-stdin >/dev/null 2>&1 || true
    fi
    BEFORE_ID=$(docker image inspect "${DOCMIND_BACKEND_IMAGE}:${IMAGE_TAG}" --format='{{.Id}}' 2>/dev/null || echo "")
    if docker pull "${DOCMIND_BACKEND_IMAGE}:${IMAGE_TAG}" >/dev/null 2>&1; then
        AFTER_ID=$(docker image inspect "${DOCMIND_BACKEND_IMAGE}:${IMAGE_TAG}" --format='{{.Id}}' 2>/dev/null || echo "")
        if [ -n "${AFTER_ID}" ] && [ "${BEFORE_ID}" != "${AFTER_ID}" ]; then
            echo "[AUTOSYNC] Newer image detected in GHCR (${DOCMIND_BACKEND_IMAGE}:${IMAGE_TAG})."
            DEPLOY_NEEDED=true
        fi
    fi
fi

if [ "${DEPLOY_NEEDED}" = true ]; then
    chmod +x "${PROJECT_ROOT}/infra/scripts/deploy.sh"
    bash "${PROJECT_ROOT}/infra/scripts/deploy.sh"
fi

