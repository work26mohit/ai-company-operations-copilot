# Production Deployment & Hardening Operations Guide (`deploy/`)

This directory contains production reverse-proxy and database/Redis initialization configs introduced in **Phase 10.1**. No AWS resources are provisioned by these files alone.

## Files in `deploy/`

- `Caddyfile`: Production HTTPS configuration for `smartcopilot-ai.duckdns.org` (same-origin static SPA + `/api/v1/*` reverse proxy, `X-Forwarded-For {remote_host}` sanitization, `12MB` upload body cap, HSTS `max-age=31536000`, CSP, sanitized JSON access logs omitting `Authorization`/`Cookie`/`X-CSRF-Token`/`Set-Cookie`, internal `:8080/healthz`).
- `Caddyfile.smoke`: Isolated local HTTP-only smoke-test configuration (`:80`, no TLS issuance, no HSTS).
- `redis/entrypoint.sh`: Writes an authenticated `redis-prod.conf` (`chmod 600`) from `REDIS_PASSWORD` without exposing credentials in `ps` / command-line arguments (`appendonly yes`, `appendfsync everysec`, `maxmemory-policy noeviction`).
- `postgres/init-roles.sh`: Initializes a dedicated non-superuser runtime database role (`POSTGRES_APP_USER`) separated from the owner/migration role (`POSTGRES_USER`).
- `systemd/smartcopilot-backup.{service,timer}`: Daily `02:00 UTC` backup unit templates invoking `scripts/backup-production.sh` (see [phase10-backup-and-restore.md](../docs/phase10-backup-and-restore.md); **not enabled** until post-deployment verification).

---

## 1. Secret Generation (Run on Target Host Only)

Never commit `.env.production` to Git and never reuse development passwords or JWT secrets.

```bash
cp .env.production.example .env.production
chmod 600 .env.production

# Generate strong URL-safe secrets (safe inside DATABASE_URL / REDIS_URL without percent-encoding):
python3 - <<'PY'
import secrets
for name, nbytes in [
    ("JWT_SECRET_KEY", 48),
    ("POSTGRES_PASSWORD", 24),
    ("POSTGRES_APP_PASSWORD", 24),
    ("REDIS_PASSWORD", 24),
    ("INITIAL_ADMIN_PASSWORD", 18),
]:
    print(f"{name}={secrets.token_urlsafe(nbytes)}")
PY
```

Edit `.env.production` with the generated values plus your `GEMINI_API_KEY`, `GROQ_API_KEY`, `TAVILY_API_KEY`, and `BACKEND_CORS_ORIGINS=["https://smartcopilot-ai.duckdns.org"]`.

---

## 2. Fail-Closed Configuration Validation

```bash
chmod +x scripts/validate-production-config.sh
./scripts/validate-production-config.sh .env.production docker-compose.prod.yml
```

Checks performed:
- Rejects placeholder or short secrets (`JWT_SECRET_KEY < 32`, `POSTGRES_PASSWORD`, `POSTGRES_APP_PASSWORD`, `REDIS_PASSWORD`, `INITIAL_ADMIN_PASSWORD`).
- Rejects `APP_ENV != production`, `DEBUG=true`, `COOKIE_SECURE=false`, `RATE_LIMIT_FAIL_CLOSED=false`.
- Enforces `POSTGRES_APP_USER != POSTGRES_USER` and verifies `DATABASE_URL` uses `POSTGRES_APP_USER`.
- Verifies `REDIS_URL` matches `REDIS_PASSWORD` cleanly (including URL-encoded special characters).
- Rejects wildcard/localhost CORS origins and empty or `0.0.0.0/0` `TRUSTED_PROXY_IPS`.
- Validates `docker compose -f docker-compose.prod.yml config -q`.

---

## 3. Sequential Production Image Build

Build sequentially to keep memory usage bounded on a `4 GiB` EC2 host:

```bash
docker compose --env-file .env.production -f docker-compose.prod.yml build backend
docker compose --env-file .env.production -f docker-compose.prod.yml build proxy
```

*(Note: `worker` shares `copilot-prod-app:${APP_IMAGE_TAG:-latest}` with `backend` so it reuses the exact same `runtime` target image.)*

---

## 4. Explicit Startup & One-Off Migration Procedure

Alembic **never** executes automatically on `backend` or `worker` startup.

```bash
# 1. Start PostgreSQL and Redis only
docker compose --env-file .env.production -f docker-compose.prod.yml up -d postgres redis

# 2. Wait for healthy status and verify target DB identity
docker compose --env-file .env.production -f docker-compose.prod.yml exec -T postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT current_database(), current_user;"

# 3. Run explicit one-off migration using POSTGRES_USER (owner/migration role)
docker compose --env-file .env.production -f docker-compose.prod.yml run --rm --no-deps \
  -e DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}" \
  backend alembic upgrade 0009_eval_observability

# 4. Start backend (non-superuser POSTGRES_APP_USER), wait healthy, then start worker and proxy
docker compose --env-file .env.production -f docker-compose.prod.yml up -d backend
docker compose --env-file .env.production -f docker-compose.prod.yml up -d worker
docker compose --env-file .env.production -f docker-compose.prod.yml up -d proxy

# 5. Bootstrap admin, optional synthetic demo data, and idempotent evaluation datasets
docker compose --env-file .env.production -f docker-compose.prod.yml exec -T backend python -m app.cli.create_admin
docker compose --env-file .env.production -f docker-compose.prod.yml exec -T backend python -m app.cli.seed_business_data --owner-email "<DEMO_USER_EMAIL>"
docker compose --env-file .env.production -f docker-compose.prod.yml exec -T backend python -m app.cli.sync_evaluation_datasets
```

---

## 5. Registration Policy & Safe Demo User Provisioning

- `ALLOW_PUBLIC_REGISTRATION` defaults to **`false`** in `production`.
- `POST /api/v1/auth/register` returns HTTP `403` (`code="registration_disabled"`), and `GET /api/v1/auth/config` instructs `/login` and `/register` to hide self-signup UI.
- **Controlled Employee Demo Provisioning:** Temporarily enable registration only in an isolated admin-monitored window, OR create a synthetic employee demo user directly via a controlled admin script/one-off command, then verify `ALLOW_PUBLIC_REGISTRATION=false` remains active and never commit credentials to Git.

---

## 6. Local Isolated Smoke Testing (Never Targets `copilot_db`)

Use a unique Compose project name (`copilot_smoke`), synthetic disposable `.env.smoke`, `CADDYFILE_PATH=./deploy/Caddyfile.smoke`, `PROD_HTTP_BIND=127.0.0.1:18080`, `PROD_HTTPS_BIND=127.0.0.1:18443`, and `PROD_DOCKER_SUBNET=172.29.0.0/24` / `PROD_PROXY_IP=172.29.0.10` so neither `copilot_db`, dev Redis `/0`, nor dev ports (`8001`, `5173`) are touched.

Stop and inspect smoke stack cleanly after verification (`docker compose --env-file .env.smoke -f docker-compose.prod.yml stop`), leaving volumes intact until explicitly approved for cleanup.

---

## 7. Troubleshooting & Rollback

- **Caddy 502 / Backend Unreachable:** Inspect `docker compose -f docker-compose.prod.yml logs --tail 50 backend proxy`. Verify `backend` healthcheck passes and both are on `copilot_prod_net`.
- **Rate Limiter `503`:** Confirm `redis` is healthy and `REDIS_PASSWORD` matches URL-decoded password in `REDIS_URL`.
- **403 / Cookie Not Persisting:** Confirm `APP_ENV=production`, `COOKIE_SECURE=true`, Caddy serves HTTPS on `smartcopilot-ai.duckdns.org`, and `VITE_API_BASE_URL=/api/v1`.
- **Rollback:** Pin `APP_IMAGE_TAG=<previous_tag>` and recreate `backend`/`worker`/`proxy` (`up -d --no-deps`). Never run `alembic downgrade` or restore DB dumps without first stopping `backend`/`worker` and capturing a pre-rollback snapshot.
