# Phase 10.1 — Production Docker Hardening Record

**Status:** Stage 10.1 Implemented & Verified Locally (No AWS resources provisioned; development `copilot_db` and `.env` untouched)

---

## 1. Architecture Summary & Dev vs. Prod Matrix

| Dimension | Development (`docker-compose.yml`) | Production (`docker-compose.prod.yml`) |
|---|---|---|
| **Compose Project / Volumes** | `ai-company-operations-copilot_*` | `${COMPOSE_PROJECT_NAME:-copilot_prod}_*` (isolated volumes & bridge) |
| **Backend & Worker Target** | `target: dev` (`1.38 GB`, `--reload`, `tests/`, pytest/mypy/ruff) | `target: runtime` (`uvicorn --workers 1`, non-root `appuser`, no dev deps/tests) |
| **Frontend Serving** | `node:22-alpine` Vite dev server (`562 MB`, `:5173`) | Multi-stage `frontend/Dockerfile.prod` (`node:22-alpine` build -> `caddy:2-alpine` runtime, zero Node.js) |
| **Reverse Proxy & TLS** | None (direct `:5173` & `:8001` HTTP) | Caddy v2 (`deploy/Caddyfile`, auto-HTTPS, HTTP->HTTPS redirect, same-origin `/api/v1/*`) |
| **Network Exposure** | `:5173` + `:8001` on `127.0.0.1` | Only Caddy `:80` & `:443`; `backend`, `worker`, `postgres`, `redis` internal-only |
| **Redis Auth & Persistence** | No password, ephemeral RDB defaults | `deploy/redis/entrypoint.sh` (`chmod 600` config, `requirepass`, AOF `everysec`, `noeviction`) |
| **PostgreSQL Privileges** | Single `copilot` role | Owner/migration role (`POSTGRES_USER`) separated from non-superuser runtime role (`POSTGRES_APP_USER`) |
| **Trusted Proxy Handling** | `TRUST_PROXY_HEADERS=false`, `127.0.0.1` | Caddy static IP (`172.28.0.10`) ONLY; overwrites `X-Forwarded-For` (`{remote_host}`); right-to-left hop validation |
| **OpenAPI / Docs** | `/docs`, `/redoc`, `/openapi.json` enabled | All three disabled (`None`) when `APP_ENV=production` |
| **Public Registration** | Enabled (`ALLOW_PUBLIC_REGISTRATION` defaults `true`) | Disabled (`ALLOW_PUBLIC_REGISTRATION` defaults `false`, `403 registration_disabled` + UI hidden) |
| **Docker Logs** | Unbounded default driver | `json-file` (`max-size: 20m`, `max-file: 5`) across all 5 services |

---

## 2. Stage 10.3 AWS EBS Mount Plan (Deferred)

In Stage 10.2/10.3 on the `t3a.medium` (`30 GB gp3` encrypted EBS) Ubuntu 24.04 EC2 host:
- Docker volumes `pgdata`, `redisdata`, `copilot_data`, `caddy_data`, `caddy_config` will reside on the encrypted EBS root/data filesystem (or explicit `/opt/copilot/volumes/{pgdata,redisdata,data,caddy_data,caddy_config}` bind directories owned by respective service UIDs).
- `copilot_data` (`/app/data`) is mounted cleanly into both `backend` and `worker` as non-root `appuser` (`uploads/`, `faiss/`, `bm25/`) without copying any development documents.
- Off-host S3 encrypted backups (`backup-prod.sh` + `restore-verify-prod.sh`) and CloudWatch Agent integration remain deferred to **Stage 10.3** and **Stage 10.6**.

---

## 3. Resource Profile & Operational Limits (4 GiB Linux Host)

- **Allocated Container Limits (`2.69 GiB` sum):** `backend` `1024m / 1.5 CPU`, `worker` `768m / 1.0 CPU` (`--concurrency=1 --max-tasks-per-child=25`), `postgres` `512m / 0.75 CPU`, `redis` `256m / 0.25 CPU`, `proxy` `128m / 0.25 CPU`.
- **Observed Production Image Sizes & Smoke Memory (`2026-12-24`):**
  - `copilot-prod-app:latest` (`backend` & `worker` shared `runtime` target): **`1.23 GB`** (down from `1.38 GB` `dev` image; `pytest`/`mypy`/`ruff`/`tests/` excluded).
  - `copilot-prod-proxy:latest` (multi-stage `frontend/Dockerfile.prod` -> `caddy:2-alpine`): **`92.5 MB`** (down from `562 MB` Node/Vite dev image; zero Node.js runtime).
  - **Idle Smoke Stack Memory (`docker stats --no-stream`):** `proxy` `11.56 MiB / 128 MiB`, `backend` `158.1 MiB / 1 GiB`, `worker` `134.2 MiB / 768 MiB`, `postgres` `23.98 MiB / 512 MiB`, `redis` `4.79 MiB / 256 MiB` (`~332.6 MiB` total 5-container footprint).
- **Headroom:** Leaves `~1.3+ GiB` for Ubuntu 24.04 OS (`~400 MiB`), CloudWatch Agent, and filesystem page cache (plus `2 GiB` swap safety buffer).
- **Concurrency & Upgrade Triggers:** Keep Uvicorn at `--workers 1` (`AGENT_MAX_CONCURRENT_RUNS=4`) so FAISS index caches and LiteLLM runtimes are not duplicated in RAM. Upgrade to `t3a.large` (`8 GiB`) if sustained host RAM exceeds `80%`, `CPUCreditBalance < 50`, or per-user FAISS indexes exceed `~1 GiB`.
