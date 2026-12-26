# DocMind Production CI/CD & Bluehost Server Setup Guide

This guide explains how **DocMind** builds its Docker image on **GitHub Actions**, stores it in **GitHub Container Registry (`ghcr.io`)**, and **automatically deploys + restarts** on your **Bluehost VPS** whenever you push or merge to `main`—with zero manual SSH restarts required.

---

## 1. Architecture Overview

```
                               ┌─────────────────────────────────────────┐
                               │       Git Push / Merge to 'main'        │
                               └────────────────────┬────────────────────┘
                                                    │
                        ┌───────────────────────────┴───────────────────────────┐
                        ▼                                                       ▼
          ┌───────────────────────────┐                           ┌───────────────────────────┐
          │   Job 1: Backend Checks   │                           │  Job 2: Frontend Checks   │
          │  • Pyright (0 errors)     │                           │  • ESLint                 │
          │  • Pytest + pgvector:pg16 │                           │  • Next.js Static Export  │
          └─────────────┬─────────────┘                           └─────────────┬─────────────┘
                        │                                                       │
                        └───────────────────────────┬───────────────────────────┘
                                                    │ Both Pass
                                                    ▼
                               ┌─────────────────────────────────────────┐
                               │   Job 3: Build & Push Docker Image      │
                               │  • Builds backend/Dockerfile in CI      │
                               │  • Pushes to ghcr.io/<owner>/docmind-backend
                               │  • Tags :sha-<7char> and :latest        │
                               └────────────────────┬────────────────────┘
                                                    │
                        ┌───────────────────────────┴───────────────────────────┐
                        ▼                                                       ▼
         ┌─────────────────────────────────────────┐           ┌───────────────────────────┐
         │   Job 4: Deploy to Bluehost VPS (SSH)   │           │     Vercel / CF Pages     │
         │  1. git fetch & reset --hard origin/main│           │  • Auto-deploys static    │
         │  2. docker login ghcr.io + compose pull │           │    Next.js frontend       │
         │  3. python -m app.db.migrate            │           └───────────────────────────┘
         │  4. docker compose up -d --no-build     │
         │  5. Probe /health/ready & auto-rollback │
         └─────────────────────────────────────────┘
```

> **Why no manual server restart?** Once configured, pushing to `main` automatically runs CI tests, builds the Docker image on GitHub, pulls the pre-built image onto Bluehost, migrates Postgres, restarts `api`/`worker` (and `caddy`), and verifies `/health/ready`—rolling back automatically if anything fails.

---

## 2. One-Time Bluehost VPS Setup

### Step 1: Verify Docker & Git Directory on Bluehost
```bash
docker --version
docker compose version
```
Make sure your SSH deploy user can run Docker without `sudo`:
```bash
sudo usermod -aG docker $USER
```
Clone the repo once (if not already present):
```bash
sudo mkdir -p /var/www/docmind
sudo chown -R $USER:$USER /var/www/docmind
git clone https://github.com/nyxus-git/DocMind.git /var/www/docmind
cd /var/www/docmind
git checkout main
```

### Step 2: Configure `.env` on Bluehost (`/var/www/docmind/.env`)
```ini
APP_ENV=production
POSTGRES_DB=docmind
POSTGRES_USER=docmind
POSTGRES_PASSWORD=your_strong_db_password
APP_SECRET_KEY=your_at_least_32_characters_random_secret_key!

# Google Gemini APIs
GOOGLE_API_KEY=your_gemini_api_key
LLM_PROVIDER=google
LLM_MODEL=gemini-3.1-flash-lite
EMBEDDING_PROVIDER=google
EMBEDDING_MODEL=gemini-embedding-001
EMBEDDING_DIMENSION=768

# Cloudflare R2 / S3 Storage
R2_ACCOUNT_ID=your_cloudflare_account_id
R2_ACCESS_KEY_ID=your_r2_access_key
R2_SECRET_ACCESS_KEY=your_r2_secret_key
R2_BUCKET=docmind-private

# Public URLs & CORS
PUBLIC_APP_URL=https://docmind.rohanmane.dev
API_BASE_URL=https://api.docmind.rohanmane.dev
CORS_ALLOWED_ORIGINS=["https://docmind.rohanmane.dev","http://localhost:3000"]
API_DOMAIN=api.docmind.rohanmane.dev
```

### Step 3: Add GitHub Actions SSH Deploy Key
On Bluehost:
```bash
ssh-keygen -t ed25519 -C "github-actions-docmind" -f ~/.ssh/github_actions_deploy -N ""
cat ~/.ssh/github_actions_deploy.pub >> ~/.ssh/authorized_keys
chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys
cat ~/.ssh/github_actions_deploy
```

---

## 3. GitHub Secrets & Variables

In **GitHub Repository → Settings → Secrets and variables → Actions**:

| Kind | Name | Example / Notes |
|---|---|---|
| Secret | `BLUEHOST_HOST` | Bluehost public IP or hostname |
| Secret | `BLUEHOST_USER` | SSH username (e.g. `root` or `rohan`) |
| Secret | `BLUEHOST_SSH_KEY` | Private key generated above (`-----BEGIN OPENSSH PRIVATE KEY----- ...`) |
| Secret | `BLUEHOST_PORT` | `22` (or custom SSH port) |
| Secret | `BLUEHOST_APP_DIR` | `/var/www/docmind` |
| Variable *(optional)* | `BLUEHOST_COMPOSE_FILE` | Defaults to `infra/compose.yaml` (Caddy). Set to `infra/compose.bluehost.yaml` if using host Nginx on port `8001`. |

*(Note: `GITHUB_TOKEN` is automatic—you do not need a separate Docker Hub password to push/pull from `ghcr.io` during GitHub Actions deploys.)*

---

## 4. Optional Pull-Mode Auto-Sync (Zero Inbound SSH Needed)

If Bluehost blocks GitHub Actions inbound SSH or you also want the server to self-update on a timer:

1. Generate a GitHub Personal Access Token (classic `read:packages` only, or make the GHCR package public) and add `GHCR_USER` + `GHCR_TOKEN` to `/var/www/docmind/.env`.
2. Install the systemd timer once on Bluehost:
   ```bash
   sudo cp /var/www/docmind/infra/systemd/docmind-autosync.service /etc/systemd/system/
   sudo cp /var/www/docmind/infra/systemd/docmind-autosync.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now docmind-autosync.timer
   ```
   Every 2 minutes, `infra/scripts/auto-sync.sh` checks `origin/main` and the `ghcr.io` image digest, and runs `infra/scripts/deploy.sh` automatically whenever a new build arrives.

---

## 5. Verifying Live Production Version After Push

Once a push to `main` finishes in GitHub Actions, verify the running container SHA without SSHing in:
```bash
curl -s https://api.docmind.rohanmane.dev/health/ready
```
The JSON response includes `"git_sha"`, `"build_timestamp"`, `"database": "connected"`, `"queued_jobs"`, `"running_jobs"`, and `"failed_jobs"`.
