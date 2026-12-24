# Phase 10.0 — Production Architecture, Deployment Audit & Cost Planning

**Project:** AI Company Operations Copilot — Agentic AI Platform  
**Author / Owner:** Mohit Marwal  
**Repository:** `https://github.com/work26mohit/ai-company-operations-copilot`  
**Planned Production Domain:** `https://smartcopilot-ai.duckdns.org`  
**Target AWS Region:** `ap-southeast-2` (Asia Pacific — Sydney)  
**Stage Status:** Phase 10.0 Audit & Architecture Plan (No AWS resources, Dockerfiles, Compose files, or source files modified)

---

## 1. Executive Summary

Phases 0–9 (including Stage 5.1 runtime reliability fixes and manual verification) are complete and verified against the isolated test harness (`copilot_test`, Redis `/1`, isolated test storage). The application is a full-stack agentic AI platform combining a React/Vite/TypeScript SPA, FastAPI backend, Celery background ingestion worker, PostgreSQL (relational data + LangGraph checkpoints + durable LLM telemetry + evaluation history), Redis (rate limits, Tavily quotas, retrieval locks, Celery broker/results), hybrid FAISS + BM25 RAG, LiteLLM (`gemini/gemini-3.5-flash-lite` primary + `groq/openai/gpt-oss-20b` fallback), and Tavily research search.

Based on repository inspection and measured Stage 5.1 runtime footprints:

1. **Deployment Topology Recommendation:** Deploy on a **dedicated EC2 instance** (**Option A**) in `ap-southeast-2` rather than co-locating blindly on the existing `KnowBase AI` EC2 instance (**Option B**), unless verified instance metrics confirm `>= 4 GiB` total RAM with `>= 2 GiB` sustained free memory and isolated Docker networks/volumes/buckets. Co-locating a 6-container stateful AI stack onto a small shared host risks OOM kills and backup/restart cross-impact on `KnowBase AI`.
2. **Compute Sizing Recommendation:** **`t3a.medium`** (2 vCPU, 4 GiB RAM, AMD EPYC, `~$34.67/mo` On-Demand before EBS/IPv4) or **`t3.medium`** (`~$38.54/mo`) with a **`30 GB gp3` encrypted EBS volume** (`~$2.70/mo`) and **`2 GiB` swap safety buffer**. `2 GiB` (`t3.small`) is tightly constrained under concurrent PDF ingestion, evaluation runs, and backup compression; x86_64 is recommended over ARM64 (`t4g`) until `faiss-cpu` and `psycopg[binary]` wheels are explicitly verified in an ARM64 build.
3. **Reverse Proxy Recommendation:** **Caddy v2 (`caddy:2-alpine`)** serving compiled static Vite assets (`dist/`) and reverse-proxying `/api/v1/*` to `backend:8000` over an internal bridge network. This eliminates the `562 MB` Node/Vite dev server container in production, enables automatic DuckDNS HTTPS via Let's Encrypt, matches Mohit's prior `KnowBase AI` operational experience, and supports same-origin `HttpOnly` + `Secure` + `SameSite=lax` cookies cleanly.
4. **Estimated Baseline Monthly Cost (`ap-southeast-2`):** Approximately **`$42–$47/month`** On-Demand (`t3a.medium` + `30 GB gp3` + 1 Public IPv4 + S3 backups + bounded CloudWatch Logs), plus variable external API usage (Gemini, Groq, Tavily).
5. **Key Production Hardening Gaps Identified Before Launch (Stage 10.1+):**
   - `frontend/Dockerfile` only runs the Vite dev server (`npm run dev` on port `5173`) — needs a multi-stage static build (`vite build` -> Caddy static root).
   - Redis has **no password (`--requirepass`)** in `docker-compose.yml`.
   - FastAPI `resolve_client_ip` takes the leftmost `X-Forwarded-For` hop when `TRUST_PROXY_HEADERS=true`; Caddy must strip client-supplied `X-Forwarded-For` (`header_up X-Forwarded-For {remote_host}`) and `TRUSTED_PROXY_IPS` must match the internal Docker proxy subnet.
   - `LocalStorageService` (`backend/app/services/storage_service.py`) is local-filesystem only (`boto3` / S3 runtime adapter is **not implemented**); EBS persistent storage paired with scheduled S3 backups (`pg_dump -Fc` + `/app/data` tarball) is the safest fit.
   - Public `/api/v1/auth/register` is open (provisions `employee` accounts) and has no automated invite/registration toggle yet — needs a deliberate public portfolio safety policy before internet exposure.

---

## 2. Current Application Inventory

Verified directly from repository files, `docker image ls`, and Stage 5.1 measurements:

| Layer / Component | Implementation & Version | Current Container / Artifact Footprint | Notes |
|---|---|---|---|
| **Frontend** | React `19.0.0`, Vite `6.2.0`, TypeScript `~5.8.0`, Tailwind CSS `^4.0.0`, Axios `^1.8.0`, React Router `^7.2.0` | `ai-company-operations-copilot-frontend`: **`562 MB`** image; `80.5 MiB` idle RAM | `frontend/Dockerfile` runs `vite --host 0.0.0.0 --port 5173` on `node:22-alpine`. |
| **Backend API** | Python `3.12-slim`, FastAPI `0.166.0`, Uvicorn `0.56.0`, SQLAlchemy `2.1.10`, Pydantic `2.14.4`, LiteLLM `1.113.1`, LangGraph `1.3.1`, `faiss-cpu==1.16.1`, `rank-bm25==0.2.2`, `pwdlib[argon2]==0.4.2` | `ai-company-operations-copilot-backend`: **`1.38 GB`** image; `382.5 MiB` active RAM (`1 GiB` limit) | `backend/Dockerfile` already defines both `dev` (`--reload`) and `runtime` (no `--reload`, non-root `appuser`) targets. |
| **Background Worker** | Celery `5.7.0` (`--concurrency=1 --max-tasks-per-child=25`), shares `backend/Dockerfile` | `ai-company-operations-copilot-worker`: **`1.38 GB`** image; `139.4 MiB` idle RAM (`512 MiB` limit) | Executes `ingest_document_task` and `reindex_user_documents_task`. |
| **PostgreSQL** | `postgres:16-alpine` (`shared_buffers=128MB`, `max_connections=50`), Alembic `1.20.1` (`0009_eval_observability`) | `435 MB` image; `101.6 MiB` RAM (`512 MiB` limit) | `30` public tables: domain models, `checkpoints` / `checkpoint_blobs` / `checkpoint_writes`, `evaluation_*`, `llm_usage_events`. |
| **Redis** | `redis:7-alpine` (`--maxmemory 192mb --maxmemory-policy noeviction`) | `58.5 MB` image; `18.2 MiB` RAM (`256 MiB` limit, `2.12 MiB` Redis used) | Celery broker & result backend (`DB 0`), rate limiter, Tavily monthly/daily/hourly quotas, per-user/per-thread locks. |
| **Storage** | Docker named volume `copilot_data` -> `/app/data` (`uploads/`, `faiss/`, `bm25/`) | `42` files in dev baseline (`~1.5 MB` compressed) | Implemented solely via `LocalStorageService`; no `boto3` or S3 client exists in `backend/app`. |
| **External Providers** | Google Gemini (`gemini-embedding-001`, `gemini/gemini-3.5-flash-lite`), Groq (`groq/openai/gpt-oss-20b`), Tavily Search (`basic` depth) | Network HTTPS outbound only | Langfuse (`LANGFUSE_ENABLED=false`) and Ragas (`EVAL_LLM_JUDGE_ENABLED=false`) disabled by default. |

---

## 3. Production Readiness Gap Analysis

| Component | Current Implementation | Production Requirement | Identified Gap | Severity | Proposed Correction | Stage |
|---|---|---|---|---|---|---|
| **Vite Development Server** | `frontend/Dockerfile` executes `npm run dev` on `:5173` | No dev server in production | Dev HMR server exposed & wastes RAM/CPU | **Critical** | Replace runtime with multi-stage build (`vite build` -> static assets) | **10.1** |
| **Production Static Frontend Serving** | `frontend` served by Node `22-alpine` (`562 MB` image) | Lightweight static HTTP serving with SPA fallback | No Nginx/Caddy static serving stage | **Critical** | Copy `/app/dist` into `caddy:2-alpine` (`try_files {path} /index.html`) | **10.1 / 10.4** |
| **FastAPI Process Configuration** | `docker-compose.yml` uses `target: dev` (`backend/Dockerfile` `runtime` has `--workers 1`) | Use `target: runtime`, zero reload, explicit proxy awareness | Compose currently targets `dev`; `runtime` should stay single-worker or explicit bounded workers with `--proxy-headers` | **High** | Switch prod Compose to `target: runtime`, `--no-access-log` or JSON logs, single Uvicorn worker (preserves process-local prewarm/eval locks & memory bounds) | **10.1** |
| **Debug Mode** | `.env.example` sets `DEBUG=false`; `Settings` rejects `DEBUG=true` in `production` | Must be `false` (`APP_ENV=production`) | None in code invariant; must verify `.env.production` sets `APP_ENV=production`, `DEBUG=false` | **Low** | Enforce in `.env.production.example` and deployment verification checklist | **10.1 / 10.5** |
| **API Docs Exposure** | `main.py` sets `docs_url=None, redoc_url=None` when `app_env == "production"` | Disable Swagger/ReDoc in production | Verify `openapi_url=None` too (`docs_url=None` still leaves `/openapi.json` active in FastAPI!) | **Medium** | Set `openapi_url = None` when `app_env == "production"` in Stage 10.1 hardening | **10.1** |
| **Non-Root Containers** | `backend`/`worker` run as `appuser`; `frontend` `node:22-alpine` runs as root unless configured | All app & proxy containers run non-root or dropped-caps minimal images | `frontend` has no non-root runtime user; Caddy/Nginx needs least privilege | **Medium** | Use `caddy:2-alpine` (ports bound on host/bridge, `cap_add: NET_BIND_SERVICE` if non-root, or standard Caddy minimal image) & verify `appuser` UID/volume permissions | **10.1 / 10.4** |
| **Docker Image Sizes** | `backend` & `worker` **`1.38 GB`** (`target: dev` includes pytest/mypy/ruff); `frontend` **`562 MB`** | Strip dev/test tools from prod images | Compose builds `target: dev`, bloating images & attack surface (`pytest`, `mypy`, `ruff`) | **High** | Prod Compose builds `backend/Dockerfile` `target: runtime` and multi-stage static `frontend` (~`40–60 MB` proxy+dist) | **10.1** |
| **Dependency Pinning** | `backend/requirements.txt` fully pinned (`==`); `frontend/package.json` uses `^`, `package-lock.json` used with `npm ci` | Deterministic builds | Verified `npm ci` uses `package-lock.json`; confirm lockfile stays committed and `pip install` stays pinned | **Low** | Keep `npm ci` + `package-lock.json` and pinned `requirements.txt` | **10.1** |
| **Health Checks** | `postgres`, `redis`, `backend`, `worker` have healthchecks; `frontend` has none | Every prod service has bounded healthcheck | `frontend`/Caddy lacks healthcheck; `backend` readiness check (`GET /api/v1/health`) works | **Medium** | Add Caddy/static HTTP healthcheck (`wget --spider http://127.0.0.1:80/healthz` or `/`) in `docker-compose.prod.yml` | **10.1 / 10.4** |
| **Graceful Shutdown** | `stop_grace_period: 15s`, `--timeout-graceful-shutdown 5` on `backend`, `lifespan` disposes pools/leases/telemetry | Clean drain of HTTP, Celery (`15s`–`30s`), checkpoints | Worker active PDF ingestion may need `30s` stop grace in prod to complete or cleanly release claim | **Low** | Increase prod `worker` `stop_grace_period: 30s`; keep `backend` `15s` | **10.1** |
| **Container Restart Policies** | `restart: unless-stopped` on all services | Auto-recover after crash/reboot | Already present; keep `unless-stopped` in prod | **Low** | Preserve `restart: unless-stopped` in `docker-compose.prod.yml` | **10.1** |
| **Container Init Process** | `init: true` added in Stage 5.1 to `backend`, `worker`, `frontend` | Reap zombie child processes cleanly | Missing only if prod Compose omits it or on new proxy service | **Low** | Include `init: true` on `backend`, `worker`, and proxy in `docker-compose.prod.yml` | **10.1** |
| **CPU & Memory Limits** | `postgres=512m`, `redis=256m`, `backend=1024m`, `worker=512m`, `frontend=256m` | Tuned to EC2 host without OOM-killing OS | Worker `512m` may be tight on large multi-page PDF chunking; `1024m` backend + `768m` worker fits 4 GiB host better | **Medium** | Tune prod Compose for 4 GiB EC2: `backend=1024m`, `worker=768m`, `postgres=512m`, `redis=256m`, `caddy=128m` | **10.1** |
| **Redis Authentication** | `redis://redis:6379/0` with **no password** | Authenticated Redis (`requirepass`) even on internal bridge network | Unauthenticated Redis inside container network; `backend`/`worker` logs must never leak `REDIS_URL` credentials | **High** | Add `--requirepass ${REDIS_PASSWORD}` to Redis command in prod Compose + authenticated `REDIS_URL`; check healthcheck & log sanitization | **10.1** |
| **Private Database Networking** | `postgres` and `redis` expose only internal `expose` (`5432`/`6379`) on `copilot_net` | Never publish `5432`/`6379` to `0.0.0.0` | Already internal-only in dev; verify prod Compose publishes **only** `80`/`443` on proxy (`backend:8000` internal only!) | **Medium** | Keep `postgres`, `redis`, `backend`, `worker` on internal bridge with zero `ports:` mappings | **10.1 / 10.2** |
| **Secure Environment Variables** | `.env` file on disk (`JWT_SECRET_KEY`, API keys, DB password) | Root-owned `0600` `.env` outside webroot, optionally backed by SSM Parameter Store | Risk of accidentally committing `.env` or weak defaults | **High** | Store prod `.env` in `/opt/copilot/.env` (`chmod 600`, outside git repo if preferred, or strictly `.gitignore`d) + strong 48+ byte secrets validated at boot | **10.2 / 10.5** |
| **Cookie Security** | `HttpOnly` refresh cookie (`/api/v1/auth`), non-HttpOnly `csrf` cookie (`/`), `SameSite=lax`, `Secure` when `app_env=="production"` | `Secure=true` over HTTPS, strict `path`, `SameSite=lax` | Refresh/login still vulnerable if proxy strips HTTPSproto or `VITE_API_BASE_URL` uses cross-origin hostname instead of `/api/v1` | **High** | Build frontend with `VITE_API_BASE_URL=/api/v1` (same-origin HTTPS on `smartcopilot-ai.duckdns.org`), `APP_ENV=production` (`COOKIE_SECURE=true`) | **10.1 / 10.4** |
| **HTTPS / TLS** | Plain HTTP localhost only (`:5173`, `:8001`) | TLS 1.2/1.3 everywhere, HSTS, auto-renewal | No TLS termination configured in repo | **Critical** | Terminate HTTPS via Caddy (`smartcopilot-ai.duckdns.org`) with auto Let's Encrypt & HTTP->HTTPS redirect | **10.4** |
| **CORS** | `BACKEND_CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]` | Strict allowlist matching `https://smartcopilot-ai.duckdns.org` only | Dev origins must not appear in prod; same-origin `/api/v1` avoids cross-origin complexity too | **Medium** | Set `BACKEND_CORS_ORIGINS=["https://smartcopilot-ai.duckdns.org"]` in prod env | **10.5** |
| **Trusted Proxy Configuration** | `TRUST_PROXY_HEADERS=false`, `TRUSTED_PROXY_IPS=["127.0.0.1","::1"]`; `resolve_client_ip` reads `X-Forwarded-For` leftmost hop (`[0]`) | Trust only the Docker reverse proxy IP/CIDR and ensure proxy overwrites client `X-Forwarded-For` | If `TRUST_PROXY_HEADERS=false`, all users share proxy IP in rate limiter; if `true` without overwriting `X-Forwarded-For` at Caddy or knowing Docker bridge subnet, attackers can spoof `X-Forwarded-For`! | **High** | Set static Docker bridge subnet (e.g., `172.28.0.0/24`), `TRUST_PROXY_HEADERS=true`, `TRUSTED_PROXY_IPS=["172.28.0.0/24"]`, and configure Caddy `header_up X-Forwarded-For {remote_host}` | **10.1 / 10.4** |
| **Request Size Limits** | App enforces `MAX_REQUEST_BODY_BYTES=1048576` (except `/documents/upload`, bounded at `MAX_UPLOAD_SIZE_MB=10`) | Reverse proxy enforces matching `request_body` cap before buffering | No reverse-proxy body limit exists yet | **Medium** | Configure Caddy `request_body { max_size 12MB }` globally (or `1MB` API / `12MB` `/api/v1/documents/upload`) | **10.4** |
| **Rate Limiting** | Redis fixed-window Lua limiter, fail-closed (`RATE_LIMIT_FAIL_CLOSED=true`), Tavily hourly/daily/monthly quotas | Distributed enforcement per real client IP & per user | Depends on trusted proxy IP accuracy (above) & Redis uptime | **Medium** | Fix trusted proxy headers + enable CloudWatch alert on `rate_limit_rejection` / Redis unavailability | **10.4 / 10.6** |
| **Logging** | App & Celery emit structured JSON logs to stdout/stderr with token/secret redaction | Bounded local Docker log rotation + CloudWatch log shipping without sensitive payloads | Default Docker `json-file` driver has **unbounded disk growth** unless `max-size`/`max-file` is set! | **High** | Add `logging: driver: json-file, max-size: "20m", max-file: "5"` on every prod service + CloudWatch Agent shipping | **10.1 / 10.6** |
| **Backup & Restore** | PowerShell `scripts/backup.ps1` + `restore-verify.ps1` (Windows-only, manual, local disk) | Automated Linux `bash` cron backup to encrypted S3 + periodic restore verification | `.ps1` scripts cannot run unmodified on Ubuntu/Amazon Linux EC2; no S3 upload exists yet | **High** | Create `scripts/backup-prod.sh` + `scripts/restore-verify-prod.sh` using `aws s3 cp` (SSE-KMS/SSE-S3) + SHA-256 manifest + cron | **10.3** |
| **Storage Persistence** | Docker named volumes (`pgdata`, `copilot_data`) on single disk | Encrypted EBS-backed persistent storage + off-instance S3 backups | No automated off-host snapshot/S3 replication yet | **High** | Back `/app/data` and `pgdata` on encrypted `gp3` EBS volume + nightly S3 backup + optional weekly EBS snapshot | **10.2 / 10.3** |
| **Database Migrations** | Manual `alembic upgrade` CLI; `env.py` targets `DATABASE_URL` | Explicit, gated `alembic upgrade <rev>` step with pre-migration backup | No automated Linux deploy script enforcing pre-migration backup & readiness check | **Medium** | Run explicit `docker compose -f docker-compose.prod.yml run --rm --no-deps backend alembic upgrade 0009_eval_observability` (or `head` after backup) in deploy runbook | **10.5** |
| **Application Startup Ordering** | `backend` depends on `postgres`/`redis` healthy; `worker` depends on `postgres`/`redis` healthy; `backend` starts even if `0009` wasn't applied (`TELEMETRY_PERSISTENCE_ENABLED` guard) | Enforce migrations before starting `backend`/`worker`; wait for proxy after `backend` healthy | `docker compose up` alone doesn't run migrations before `backend` boots | **Medium** | Use explicit staged deploy sequence: `postgres`/`redis` -> migrate -> `backend`/`worker` -> `sync_evaluation_datasets` -> `caddy` | **10.5** |
| **Public Demo Account Security** | Open `POST /api/v1/auth/register` (`employee`); `create_admin.py` via `INITIAL_ADMIN_*`; synthetic `seed_business_data.py` | Protect admin, prevent abuse of paid LLM/Tavily keys, allow safe recruiter demo | Open registration lets anyone on internet consume Gemini/Groq/Tavily quota unless gated or tightly capped | **Critical** | Add registration policy decision (invite/admin-created demo user vs toggleable open register + tight quotas) in Stage 10.1/10.5; never publish admin credentials | **10.1 / 10.5** |
| **Refresh Race After DB Commit** | Stage 5.1 added `is_disconnected` pre-commit check + `navigator.locks` cross-tab lock | Graceful handling if response drops *after* DB commit | Window drastically reduced (`93 ms` refresh latency vs `15 s` client timeout), though post-commit network drop before browser receives `Set-Cookie` still forces safe re-login (`401` reuse detection preserved) | **Low** | Preserve strict reuse detection (no grace window weakening); ensure fast `93 ms` refresh on native Linux + HTTPS keepalive | **10.4** |

---

## 4. Proposed AWS Architecture (`ap-southeast-2` — Sydney)

### Option A (Separate Dedicated EC2 Instance) vs. Option B (Co-Located on Existing `KnowBase AI` EC2)

| Dimension | Option A: Dedicated EC2 Instance *(Recommended)* | Option B: Co-Located on Existing `KnowBase AI` EC2 |
|---|---|---|
| **CPU & RAM** | Dedicated `2 vCPU / 4 GiB` (`t3a.medium`/`t3.medium`) for Copilot's 6 containers (`postgres`, `redis`, `backend`, `worker`, `caddy`, CloudWatch agent) | Shared CPU/RAM with `KnowBase AI` (likely its own Postgres/Redis/backend/worker/Caddy); unknown specs (`? vCPU / ? GiB`) risk OOM contention |
| **Storage** | Dedicated encrypted `30 GB gp3` EBS volume (`pgdata`, `copilot_data`, OS, Docker layers) | Shares root EBS IOPS/capacity; Docker build/logs from one app can exhaust disk for the other |
| **Security Isolation** | Separate IAM instance role, separate S3 backup prefix/bucket, separate Security Group, separate `/opt/copilot/.env` secrets | Blast-radius coupling: compromise or root container breakout in either app exposes both apps' secrets and DBs |
| **Operational Complexity** | Clean standalone Compose stack + standalone Caddy `:80/:443` for `smartcopilot-ai.duckdns.org` | Must merge or proxy across two Docker networks via a shared host Caddy (`port 80/443` conflict if two Caddys run!) |
| **Failure Isolation** | `backend` rebuilds, OS reboots, or heavy PDF ingestion spikes cannot affect `KnowBase AI` uptime | Any host reboot, Docker restart, swap storm, or disk fill impacts `KnowBase AI` |
| **Backup Strategy** | Independent `pg_dump` + `/app/data` + EBS snapshot lifecycle without coordinating around `KnowBase AI` | Coupled backup windows and shared snapshot/volume lifecycle |
| **Monthly Cost** | `~$42–$47/mo` incremental (`t3a.medium` + `30 GB gp3` + IPv4 + S3 + CW Logs) | `$0` extra compute/IPv4 **only if** existing EC2 already has `>= 2 GiB` spare RAM & `>= 20 GB` spare disk (still adds EBS/S3/CW incremental cost) |
| **Deployment Risk** | **Low** — zero risk to `KnowBase AI` | **High** — port `80/443` Caddy conflict, memory starvation, and accidental disruption of `KnowBase AI` |

**Recommendation:** **Option A (Dedicated EC2 Instance in `ap-southeast-2`)** is strongly recommended for reliability, clean portfolio isolation, and zero disruption to `KnowBase AI`. Option B is viable **only** if you inspect the existing `KnowBase AI` instance and confirm `>= 8 GiB` total RAM (`>= 2.5 GiB` persistently free), `>= 25 GB` free disk, and accept converting `KnowBase AI`'s Caddy into a multi-domain shared host proxy.

---

## 5. Architecture Diagram

```mermaid
flowchart TB
    User["Browser / Recruiter (HTTPS)"] -->|"TLS 443 / ACME 80"| DNS["DuckDNS: smartcopilot-ai.duckdns.org"]
    DNS -->|"Public Elastic IPv4"| SG["EC2 Security Group (TCP 80, 443 only; No SSH 22)"]
    SG --> Caddy["Caddy v2 Container (caddy:2-alpine, 128m)"]

    subgraph EC2["EC2 Instance (ap-southeast-2, t3a.medium / 2 vCPU / 4 GiB RAM)"]
        Caddy -->|"GET /* (SPA dist/)"| Static["Static React Bundle (/srv/dist)"]
        Caddy -->|"Reverse Proxy /api/v1/*"| Backend["FastAPI + Uvicorn Runtime (1024m, non-root)"]

        subgraph InternalNet["Private Docker Bridge Network (172.28.0.0/24, No Published Ports)"]
            Backend -->|"SQLAlchemy + AsyncPostgresSaver"| Postgres["PostgreSQL 16 (512m, pgdata volume)"]
            Backend -->|"Auth Redis: Rate Limit, Quotas, Locks"| Redis["Redis 7 (256m, requirepass, 192mb max)"]
            Backend -->|"Celery Task Enqueue"| Redis
            Worker["Celery Worker Runtime (768m, conc=1)"] -->|"BRPOP / Result Backend"| Redis
            Worker -->|"Sync SQLAlchemy"| Postgres
            Backend <-->|"Shared Private EBS Volume"| DataVol["copilot_data (/app/data: uploads, faiss, bm25)"]
            Worker <-->|"Shared Private EBS Volume"| DataVol
        end

        CWAgent["CloudWatch Agent / Docker JSON Logs (20m x 5)"] -->|"IAM Role (No Keys)"| CWLogs["Amazon CloudWatch Logs (14-30d retention)"]
        BackupCron["Nightly Cron: pg_dump -Fc + tar.gz + SHA-256"] -->|"IAM Role (SSE-KMS/S3)"| S3["Private S3 Backup Bucket (Block Public Access)"]
    end

    Backend -->|"HTTPS Outbound (LiteLLM)"| Gemini["Google Gemini API"]
    Backend -->|"HTTPS Outbound (Fallback)"| Groq["Groq API"]
    Backend -->|"HTTPS Outbound (Research)"| Tavily["Tavily Search API"]
    Worker -->|"HTTPS Outbound (Embeddings)"| Gemini
    Admin["Developer Admin Session"] -->|"AWS SSM Session Manager (No SSH Port)"| EC2
```

---

## 6. EC2 Sizing Analysis

### Component-Level Memory & CPU Budget (Production Profile)

Grounded in measured local runtime footprints (`docs/DEPLOYMENT.md` + Stage 5.1 `docker stats`) plus production additions:

| Workload Component | Idle Footprint | Peak Active Estimate | Proposed Prod Limit | Notes / Drivers |
|---|---:|---:|---:|---|
| **FastAPI `backend` (`runtime`)** | `~180 MiB` | `~450–650 MiB` | `1.5` CPU / `1024m` | LiteLLM init, LangGraph checkpoints, `4` concurrent agent semaphore runs, FAISS LRU cache (`16` indexes), evaluation lease runner |
| **Celery `worker` (`runtime`)** | `~140 MiB` | `~250–450 MiB` | `1.0` CPU / `768m` | `--concurrency=1`, `--max-tasks-per-child=25`, `FAISS_NUM_THREADS=1`, PDF parsing + Gemini batching + FAISS/BM25 atomic index rebuilds |
| **PostgreSQL `16-alpine`** | `~35–102 MiB` | `~180–300 MiB` | `0.75` CPU / `512m` | `shared_buffers=128MB`, `max_connections=50` (backend `5+5`, checkpointer `1–4`, worker `2+2`, sync reader `2`) |
| **Redis `7-alpine`** | `~18 MiB` | `~64–192 MiB` | `0.25` CPU / `256m` | `--maxmemory 192mb --maxmemory-policy noeviction` |
| **Caddy `2-alpine` (Static + TLS)** | `~20 MiB` | `~40–64 MiB` | `0.25` CPU / `128m` | Replaces `80–106 MiB` Vite dev server (`562 MB` image) |
| **Ubuntu/Amazon Linux OS + Docker + CW Agent** | `~350–450 MiB` | `~500 MiB` | Host OS | Journald, `dockerd`, `containerd`, `amazon-ssm-agent`, `amazon-cloudwatch-agent` |
| **On-Demand Burst (Backups / `docker compose build`)** | — | `~300–500 MiB` | Sequential | `pg_dump` + `tar -czf` nightly; build images sequentially (never build while serving heavy user traffic on 2 GiB) |
| **Total Steady Active Sum** | **`~750–900 MiB`** | **`~1.5–2.2 GiB`** | **Sum limits: `2.69 GiB` containers** | Leaves `~1.8–2.5 GiB` OS page cache & headroom on a **4 GiB** instance |

> **WSL2 Contention vs. Production EC2 Linux:** Historical `260 s` login and `10 s` trivial `401` pauses on the Windows laptop (`8 GiB` total RAM shared by Windows OS, IDE, browser, and WSL2 `vmmem` paging `~4.4 GB` to disk) were caused by host RAM overcommit + `64 MiB × 4` Argon2id swap thrashing, not intrinsic FastAPI overhead. On a dedicated Linux EC2 instance backed by `gp3` EBS (`3000 IOPS` baseline) with no Windows GUI or WSL2 virtualization layer and OWASP `19 MiB × 1` Argon2id (`~45–67 ms`), those paging stalls do not occur.

### Instance Comparison (`ap-southeast-2`, x86_64 vs. ARM64)

| Instance | Arch | vCPU / RAM | Feasibility & Trade-Offs | Verdict |
|---|---|---|---|---|
| `t3.small` | x86_64 | 2 vCPU / 2 GiB | Active peak (`~1.5–2.2 GiB`) consumes virtually all physical RAM; requires `2 GiB` swap and **cannot** safely run `docker compose build` or evaluation bursts without risking OOM/latency spikes | **Minimum Demo Only** (not recommended for public portfolio reliability) |
| **`t3a.medium`** | x86_64 (AMD) | 2 vCPU / **4 GiB** | Comfortable `~1.8+ GiB` headroom, native x86 wheels (`faiss-cpu`, `psycopg`), ~10% cheaper than `t3.medium`, `20%` baseline CPU per vCPU (`24` credits/hr) | **Recommended Baseline** |
| **`t3.medium`** | x86_64 (Intel) | 2 vCPU / **4 GiB** | Same 4 GiB profile on Intel Xeon (`~$3.87/mo` more than `t3a.medium`); choose if `t3a.medium` AZ capacity is constrained in `ap-southeast-2` | **Recommended Alternative** |
| `t4g.medium` | ARM64 (Graviton) | 2 vCPU / 4 GiB | ~20% cheaper than `t3`, **however** `faiss-cpu==1.16.1`, `psycopg[binary]`, and `greenlet` ARM64 compatibility/performance have **not** been tested in this repo | **Deferred** (do not deploy without isolated ARM64 build + full test verification) |
| `t3a.large` / `t3.large` | x86_64 | 2 vCPU / **8 GiB** | Needed only if document volume grows (`> 50k` dense FAISS chunks cached per user), Ragas LLM-as-judge runs heavily, or `KnowBase AI` co-locates | **Scale-Up Target** |

### Burstable CPU Credit Behavior & Upgrade Triggers
- `t3` / `t3a` launch in **Unlimited mode** by default: sustained usage above `20%` baseline CPU (`24` credits/hour earned) draws from accrued credits, and once depleted charges **`$0.05/vCPU-hour`** surplus. Switch EC2 Credit Specification to **Standard** (or set a CloudWatch billing/CPU-credit alarm at `CPUCreditBalance < 50`) so unexpected abuse loops cannot trigger surprise CPU surplus charges.
- **Upgrade Triggers (`t3a.medium` -> `t3a.large` / `8 GiB`):**
  1. Host memory utilization exceeds `80%` sustained or swap usage `> 256 MiB`.
  2. `CPUCreditBalance` stays below `50` during normal daytime traffic.
  3. `/app/data/faiss` index memory footprint + PostgreSQL `copilot_db` exceeds `1.5 GiB` combined.

---

## 7. AWS Cost Model (`ap-southeast-2` — Sydney)

*Pricing Reference Date: **2026-12-24** (`search_web` lookup against AWS Sydney `ap-southeast-2` Linux On-Demand rates and global IPv4 meters). Items marked **[Estimate]** should be confirmed in the [AWS Pricing Calculator](https://calculator.aws/#/) for your exact account before provisioning. Do not assume AWS Free Tier eligibility or promotional credits cover every charge.*

| Service / Resource | Monthly Assumption (Small Production) | Rate Reference (`ap-southeast-2`) | Est. Monthly Cost (USD) |
|---|---|---|---:|
| **EC2 Compute (`t3a.medium`)** | `730 hrs/mo` (24×7), Linux On-Demand *(alt: `t3.medium` = `$38.54/mo`)* | `$0.0475 / hr` (`t3a.medium`) | **$34.68** |
| **EBS `gp3` Root/Data Volume** | `30 GB` encrypted `gp3` (`3,000 IOPS`, `125 MB/s` baseline included) | `~$0.088–$0.092 / GB-mo` **[Estimate]** | **$2.70** |
| **Public IPv4 Address (EIP)** | `1` attached Elastic IP (`730 hrs/mo`) | `$0.005 / hr` (global AWS IPv4 rate) | **$3.65** |
| **S3 Backup Storage (Standard)** | `~5 GB` versioned paired DB + `/app/data` backups | `~$0.028 / GB-mo` **[Estimate]** | **$0.14** |
| **S3 Requests (PUT/LIST/GET)** | Nightly backups + monthly restore tests (`< 2,000` reqs/mo) | Per-1,000 request tiers **[Estimate]** | **$0.02** |
| **EBS Snapshots (Optional Weekly)** | Incremental blocks on `30 GB` volume (`~5–10 GB` delta) | `~$0.055 / GB-mo` in Sydney **[Estimate]** | **$0.40** *(optional)* |
| **CloudWatch Logs + Custom Metrics** | `< 2 GB/mo` bounded app/proxy logs (`14–30d` retention); within permanent 5 GB free tier; 2–3 custom RAM/disk metrics | First 5 GB CW Logs free; custom metrics `~$0.30/metric` **[Estimate]** | **$0.00 – $1.00** |
| **Data Transfer Out** | `< 5 GB/mo` portfolio SPA + JSON API responses | Tiered internet egress (`~$0.114/GB` in Sydney after any applicable 100 GB free egress tier) **[Estimate]** | **$0.00 – $0.60** |
| **Burstable CPU Surplus (`t3a`)** | Standard mode (recommended) or low portfolio traffic | `$0.00` in Standard mode (`$0.05/vCPU-hr` if Unlimited depleted) | **$0.00** |
| **Total AWS Infrastructure** | **Steady-state monthly baseline (`t3a.medium`)** | *(With `t3.medium`: **~$45.45 – $48.05/mo**)* | **~$41.59 – $43.19 / mo** |
| **External APIs (Optional Variable)** | Gemini (`embedding-001`, `gemini-3.5-flash-lite`), Groq (`gpt-oss-20b`), Tavily (`basic`, capped at `1000` credits/mo) | Provider metered / free tiers | **$0 – $10 / mo** *(usage-bound)* |

**Pricing Verification Steps in AWS Pricing Calculator (`https://calculator.aws/#/`):**  
1. Select Region **Asia Pacific (Sydney) `ap-southeast-2`**.  
2. Add **Amazon EC2**: Linux, Shared Tenancy, `t3a.medium` (`730 hours`, On-Demand), `30 GB gp3` EBS.  
3. Add **Amazon VPC**: `1` Public IPv4 address (`730 hours`).  
4. Add **Amazon S3**: `5 GB` S3 Standard + `1,000` PUT/GET requests.  
5. Add **Amazon CloudWatch**: `2 GB` Logs ingested, `30 days` retention, `3` custom metrics (RAM, disk, alarm).

---

## 8. Production Docker Architecture

Preserve `docker-compose.yml` untouched for local development, and introduce production-specific manifests in Stage 10.1:
- `docker-compose.prod.yml`
- Multi-stage `frontend/Dockerfile.prod` (or `target: prod` inside `frontend/Dockerfile`) building static `/app/dist` (`VITE_API_BASE_URL=/api/v1`) and packaging only `caddy:2-alpine` + static assets (`~45–60 MB` vs `562 MB` dev image).
- `backend/Dockerfile` building **`target: runtime`** (already excludes `requirements-dev.txt`, `tests/`, `--reload`, `pytest`, `mypy`, `ruff`; runs as non-root `appuser`).
- `.env.production.example` template with strict production placeholders and zero development defaults.

### Planned `docker-compose.prod.yml` Service Profile
- **Private Docker Bridge (`copilot_net`):** Explicitly configured subnet (e.g., `172.28.0.0/24`) so `TRUSTED_PROXY_IPS=["172.28.0.0/24"]` never trusts arbitrary outside peers.
- **`proxy` (`caddy:2-alpine`):** `init: true`, `restart: unless-stopped`, `mem_limit: 128m`, `cpus: 0.25`, **only** container publishing ports `80:80` and `443:443` (plus UDP `443:443` for HTTP/3 if desired), volumes `caddy_data`, `caddy_config`, `/opt/copilot/Caddyfile:ro`.
- **`backend` (`target: runtime`):** `init: true`, `restart: unless-stopped`, `stop_grace_period: 15s`, `mem_limit: 1024m`, `cpus: 1.5`, **no `ports:`**, `expose: ["8000"]`, `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1 --timeout-graceful-shutdown 5`.
- **`worker` (`target: runtime`):** `init: true`, `restart: unless-stopped`, `stop_grace_period: 30s`, `mem_limit: 768m`, `cpus: 1.0`, `--concurrency=1 --max-tasks-per-child=25`, **no `ports:`**, shared `copilot_data:/app/data`.
- **`postgres:16-alpine`:** `restart: unless-stopped`, `mem_limit: 512m`, `cpus: 0.75`, `shared_buffers=128MB`, `max_connections=50`, `pgdata:/var/lib/postgresql/data`, internal-only.
- **`redis:7-alpine`:** `restart: unless-stopped`, `mem_limit: 256m`, `cpus: 0.25`, `--requirepass ${REDIS_PASSWORD} --maxmemory 192mb --maxmemory-policy noeviction --appendonly yes --appendfsync everysec`, `redisdata:/data`, internal-only.
- **Bounded Logs on All 5 Services:**
  ```yaml
  logging:
    driver: json-file
    options:
      max-size: "20m"
      max-file: "5"
  ```

---

## 9. Networking and Security Design

### EC2 Network, Host & Access Security
- **Security Group (Inbound):** Allow TCP `80` (`0.0.0.0/0` -> ACME + immediate HTTP-to-HTTPS redirect) and TCP `443` (`0.0.0.0/0` -> Caddy HTTPS) **only**. **No TCP `22` (SSH)** exposed publicly.
- **Security Group (Outbound):** Allow HTTPS (`443`) for Gemini, Groq, Tavily, S3, CloudWatch, SSM, apt/Docker registry updates, plus DNS (`53`).
- **Admin Access:** Use **AWS Systems Manager (SSM) Session Manager** (`aws ssm start-session`) via the IAM instance profile.
- **IMDSv2:** Set EC2 metadata options to **`HttpTokens=required`** (`IMDSv2` only), `HttpPutResponseHopLimit=1` (blocks containers from reaching host EC2 metadata directly while host CW Agent & backup cron retain access).
- **Host Firewall (`ufw`):** Default deny incoming, allow `80/tcp` and `443/tcp`, enable automatic `unattended-upgrades` for OS security patches, and encrypt the `30 GB gp3` EBS root/data volume with AWS KMS (`ebs-encryption`).
- **Secrets Management:** Store production `.env.production` on host at `/opt/copilot/.env` (`chown root:root`, `chmod 600`, or SSM Parameter Store fetched at deploy time into `/opt/copilot/.env` — never committed to Git).
- **Redis Password Alignment:** Enable `--requirepass ${REDIS_PASSWORD}` on Redis and URL-encode `${REDIS_PASSWORD}` into `REDIS_URL=redis://:${REDIS_PASSWORD}@redis:6379/0` (`effective_celery_broker_url`, `effective_celery_result_backend`, `RedisManager`, `FaissIndexStore`, `Bm25IndexStore`, and `user_write_lock` all read `REDIS_URL`). Update worker/backend healthchecks to authenticate cleanly without logging credentials.

---

## 10. IAM Requirements

Attach one EC2 Instance Profile (`copilot-prod-ec2-role`, least privilege) containing:
1. `AmazonSSMManagedInstanceCore` (SSM Session Manager — no SSH keys needed).
2. **S3 Backup Policy (Scoped to Dedicated Bucket Only):**
   - `s3:ListBucket` on `arn:aws:s3:::<copilot-backups-bucket>`
   - `s3:PutObject`, `s3:GetObject`, `s3:AbortMultipartUpload` on `arn:aws:s3:::<copilot-backups-bucket>/prod/*` *(never grant `s3:DeleteObject` to the runtime instance role so compromise cannot wipe versioned S3 backups)*.
3. **CloudWatch Policy (Scoped):**
   - `logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents`, `logs:DescribeLogStreams` on `arn:aws:logs:ap-southeast-2:<ACCOUNT_ID>:log-group:/copilot-prod/*`
   - `cloudwatch:PutMetricData` (conditioned on `"cloudwatch:namespace": "CWAgent"` / `"CopilotProd"`).

---

## 11. Persistent Storage Design

### Storage Abstraction Audit Finding
Inspection of [storage_service.py](file:///f:/ai-company-operations-copilot/backend/app/services/storage_service.py), [document_service.py](file:///f:/ai-company-operations-copilot/backend/app/services/document_service.py), and [ingestion_service.py](file:///f:/ai-company-operations-copilot/backend/app/services/ingestion_service.py) confirms:
- Only `LocalStorageService` exists (`uploads/<user_id>/<doc_id>.<ext>`), writing atomically via `.tmp` + `os.replace`.
- **No S3 runtime storage backend (`boto3`) is implemented** despite `S3_ENABLED` placeholder comments in `.env.example`.
- Both `backend` and `worker` share `/app/data` (`copilot_data` volume) for `uploads/`, `faiss/`, and `bm25/`, coordinated by Redis distributed locks (`user_write_lock`).

### Storage Option Comparison

| Option | Design | Assessment | Verdict |
|---|---|---|---|
| **Local EBS Only** | Docker volumes on EC2 `gp3` EBS | Fast local POSIX I/O for FAISS `index.faiss`, BM25 `index.json`, Postgres, Redis AOF; vulnerable if EBS/AZ fails without off-host backup | Insufficient alone |
| **Primary S3 Object Storage (Runtime)** | Refactor upload/retrieval to stream documents from S3 + sync local FAISS/BM25 cache | Requires new `boto3` runtime dependency + S3 upload/download error paths; FAISS & Postgres **cannot** run directly on S3 | Unnecessary complexity for single-node EC2 |
| **EBS Local Runtime + S3 Versioned Backups *(Recommended)*** | Keep `LocalStorageService` on encrypted `gp3` EBS (`/opt/copilot/data` bind mount or `copilot_data` named volume) + nightly encrypted S3 sync | Zero runtime code churn, fast POSIX atomic index swaps (`os.replace`), durable off-host disaster recovery | **Recommended** |

### Consistency & Recovery Guarantees
- **Worker/Backend Shared Storage:** Keep single EC2 host with `copilot_data` mounted to both `backend` and `worker`, `user_write_lock` serialized per user in Redis, and `POST /api/v1/documents/reindex` (`reindex_user_documents_task`) available to deterministically rebuild a user's FAISS + BM25 indexes from PostgreSQL `document_chunks` / stored uploads if an index file ever drifts.
- **Deletion:** Deleting a document removes its DB rows, uploaded source file, and updates/rebuilds user FAISS + BM25 indexes atomically under `user_write_lock`.

---

## 12. Database Initialization Strategy

### Fresh Production Init vs. Migrating `copilot_db`

| Approach | Description | Pros | Cons / Decision |
|---|---|---|---|
| **Fresh Production Init *(Recommended)*** | Boot new `copilot_db_prod` on EC2, run `alembic upgrade 0009_eval_observability`, create fresh prod admin via CLI, seed synthetic business demo data, sync 44 synthetic eval cases | Zero dev token/session/user/upload leakage; separate DB & JWT credentials; clean telemetry baseline | Existing local dev documents (`2` PDFs) won't exist unless uploaded separately |
| **Migrate Dev `copilot_db`** | Restore dev dump to prod | Preserves dev chat/uploads | Carries over dev `refresh_tokens`, `users`, `security_events`, and old dev-hashed accounts; unnecessary unless explicitly requested |

**Idempotent Initialization Sequence (Stage 10.5):**
1. Start `postgres` + `redis` only -> verify `psql` database identity (`copilot_db_prod`) and empty/expected Alembic state.
2. Run `alembic upgrade 0009_eval_observability` (explicitly targeting `0009_eval_observability`, matching Stage 3C safety pattern).
3. Run `python -m app.cli.create_admin` with unique production `INITIAL_ADMIN_EMAIL` and strong `INITIAL_ADMIN_PASSWORD` (refuses role escalation or duplicate overwrite on restart).
4. Optionally run `python -m app.cli.seed_business_data` for synthetic Phase 5 demo records (idempotent; skips existing refs).
5. Run `python -m app.cli.sync_evaluation_datasets` twice (registers 4 datasets / 44 synthetic cases idempotently).
6. Enable `TELEMETRY_PERSISTENCE_ENABLED=true` (keep `LANGFUSE_ENABLED=false`, `EVAL_LLM_JUDGE_ENABLED=false`).

---

## 13. Reverse Proxy and HTTPS Design (`Caddy` vs. `Nginx`)

| Criterion | Caddy v2 (`caddy:2-alpine`) *(Recommended)* | Nginx (`nginx:1.27-alpine` + Certbot) |
|---|---|---|
| **Operational Simplicity** | Single ~20-line `Caddyfile`; built-in ACME automation | Requires separate `certbot` container/cron + reload hook + `nginx.conf` TLS boilerplate |
| **HTTPS Cert Automation** | Native Let's Encrypt issuance + auto-renewal in `caddy_data` volume | External Certbot orchestration (`webroot` or DNS plugin) |
| **Prior User Familiarity** | Already used by Mohit for `KnowBase AI` | Requires separate maintenance pattern |
| **React SPA Routing** | `try_files {path} /index.html` + `file_server` | `try_files $uri /index.html` |
| **FastAPI / Streaming Support** | Built-in `reverse_proxy backend:8000` with flush/timeout controls | `proxy_pass` + manual HTTP/1.1 + `proxy_buffering off` + `proxy_read_timeout 150s` |
| **DuckDNS Compatibility** | Works cleanly with Let's Encrypt HTTP-01 / TLS-ALPN-01 on `smartcopilot-ai.duckdns.org` | Works with Certbot HTTP-01 |
| **Request Body Limits** | `request_body { max_size 12MB }` | `client_max_body_size 12m` |
| **Security Headers & Proxy Trust** | `header { Strict-Transport-Security ... }` + `header_up X-Forwarded-For {remote_host}` | `add_header ... always` + `proxy_set_header X-Forwarded-For $remote_addr` |

### Domain, DNS, Same-Origin & Cookie Plan (`smartcopilot-ai.duckdns.org`)
1. **Elastic IPv4 + DuckDNS:** Attach an AWS Elastic IPv4 to the EC2 instance and update `smartcopilot-ai.duckdns.org` A record to that static Elastic IP (avoiding dynamic public IP breaks on instance stop/start). Keep a DuckDNS update token outside Git only if dynamic IP updates are ever used.
2. **Same-Origin Routing:** Build frontend with `VITE_API_BASE_URL=/api/v1`. Caddy serves:
   - `/api/v1/*` -> `reverse_proxy backend:8000` (with `header_up X-Forwarded-For {remote_host}` overwriting spoofed client headers, `header_up X-Forwarded-Proto {scheme}`, and `response_header_timeout 150s` to accommodate `RESEARCH_MAX_EXECUTION_SECONDS=120`).
   - `/*` -> static `/srv/dist` with `try_files {path} /index.html` fallback.
3. **Cookies & CORS:** Under HTTPS same-origin `smartcopilot-ai.duckdns.org`, `APP_ENV=production` automatically activates `is_cookie_secure=True`:
   - `copilot_refresh_token`: `HttpOnly=True`, `Secure=True`, `SameSite=lax`, `Path=/api/v1/auth`.
   - `copilot_csrf_token`: `HttpOnly=False`, `Secure=True`, `SameSite=lax`, `Path=/`.
   - `BACKEND_CORS_ORIGINS=["https://smartcopilot-ai.duckdns.org"]` (never `*`, never `http://localhost`).
4. **Security Headers at Caddy:** `Strict-Transport-Security "max-age=31536000; includeSubDomains"`, `X-Content-Type-Options "nosniff"`, `X-Frame-Options "DENY"`, `Referrer-Policy "strict-origin-when-cross-origin"`.
5. **FastAPI `docs_url` / `openapi_url`:** Keep Swagger/ReDoc disabled (`app_env == "production"`); also set `openapi_url=None` in Stage 10.1 so `/openapi.json` is not exposed publicly.

---

## 14. LLM Provider Strategy

- **Keep Existing LiteLLM Gateway:** Retain `gemini/gemini-3.5-flash-lite` primary (`LLM_REQUEST_TIMEOUT_SECONDS=15`, `LLM_MAX_RETRIES=1`), `groq/openai/gpt-oss-20b` fallback (`LLM_FALLBACK_ENABLED=true`), `gemini-embedding-001` (`768` dim), and Tavily `basic` depth (`RESEARCH_MAX_EXECUTION_SECONDS=120`, `RESEARCH_MAX_SEARCH_CALLS=4`, `RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET=1000`).
- **Keep Optional Services Disabled:** `LANGFUSE_ENABLED=false`, `LANGFUSE_INCLUDE_TEXT_PAYLOADS=false`, `EVAL_LLM_JUDGE_ENABLED=false`, `AWS_BEDROCK_ENABLED=false` (Bedrock remains an optional future enterprise swap via LiteLLM IAM credentials, not enabled for cost-conscious portfolio launch).
- **Cost & Abuse Protections:** Enforce Google Cloud / Groq / Tavily billing hard caps at the provider consoles in addition to Redis hourly/daily/monthly application quotas (`RATE_LIMIT_FAIL_CLOSED=true`).

---

## 15. Public Demonstration Safety & Auth Hardening

### Production Auth & Argon2id Review
- **Cookies & CSRF:** `APP_ENV=production` forces `COOKIE_SECURE=True`, `HttpOnly=True` refresh token (`Path=/api/v1/auth`), `SameSite=lax`, and double-submit `X-CSRF-Token` checked with `hmac.compare_digest` plus `Origin` validation against `https://smartcopilot-ai.duckdns.org`.
- **Argon2id Parameters:** Stage 5.1 configured `Argon2Hasher(time_cost=2, memory_cost=19456, parallelism=1)` (OWASP minimum Argon2id recommendation, `~45–67 ms` per verify vs `14,000+ ms` for `64 MiB × 4`). Keep these parameters on a `4 GiB` EC2 (`1.5 CPU` container) — they provide OWASP-compliant resistance without CPU/RAM starvation under concurrent logins.
- **Disconnect-Safe Refresh & Cross-Tab Lock:** `performSingleFlightRefresh()` coordinates tabs via `navigator.locks`, while `AuthService.refresh_session()` rolls back without rotating if `request.is_disconnected()` detects client abort pre-commit. Refresh-token reuse detection (`revoke_all_for_user`) stays strictly enforced.

### Public Portfolio Safety & Safe Recruiter Workflow
Because live public traffic can reach `https://smartcopilot-ai.duckdns.org` with real Gemini/Groq/Tavily API keys configured:
1. **Never publish Admin or Demo credentials in GitHub, README, or frontend code.** Share a time-bounded recruiter demo employee credential privately (e.g., via resume/cover-letter/private message or an explicit post-deploy demo user created via CLI/API).
2. **Registration Gate Recommendation:** Currently `POST /api/v1/auth/register` allows anyone on the internet to self-register an `employee` account (`15/min/IP`) and then run Gemini/Groq/Tavily workflows (`30/min` agent, `15/min` research, `20/min` upload, `40/hr` searches). **Recommended User Decision:** Add an environment flag `ALLOW_PUBLIC_REGISTRATION=false` in Stage 10.1 (disabling self-registration in public demo mode unless explicitly opened) OR keep self-registration behind strict quotas (`RATE_LIMIT_REGISTER_PER_WINDOW=5`, `RESEARCH_GLOBAL_DAILY_SEARCH_BUDGET=100`, `RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET=1000`, `MAX_UPLOAD_SIZE_MB=10` + per-user document cap review).
3. **Synthetic Business Data & Non-Mutating Guarantee:** Only synthetic `CUST-1001`..`CUST-1010` business records exist; `request_refund` / `create_support_ticket` require Admin HITL approval and perform no real payment/PSP API calls.
4. **Admin & Evaluation Isolation:** Employee demo users cannot view `/evaluations`, `/security`, `/approvals` admin actions, or organization-wide telemetry (`require_admin` enforced server-side).
5. **Safe Recruiter Demo Flow:** Recruiter logs in with the non-admin demo employee account -> queries Knowledge Base & cites uploaded sample policy docs -> checks `CUST-1001` / `ORD-1001` read-only tools -> triggers a synthetic refund approval request (`pending_approval`, cannot self-approve) -> runs a bounded Tavily research query -> views personal conversation history.

---

## 16. Monitoring Strategy

Avoid duplicating Stage 1–5 PostgreSQL telemetry (`llm_usage_events`, `agent_runs`, `security_events`, `evaluation_runs`) inside CloudWatch Metrics:
1. **CloudWatch Agent (Host Metrics, 60s interval):** Collect EC2 `mem_used_percent`, `disk_used_percent` (`/`), `swap_used_percent`, alongside native AWS EC2 `CPUUtilization` and `CPUCreditBalance`.
2. **Bounded CloudWatch Logs (`14–30 days` retention):** Ship structured JSON container logs from Docker (`backend`, `worker`, `caddy` access/error logs) — already scrubbed of raw prompts, document text, passwords, JWTs, API keys, and PII. Keep `LOG_LEVEL=INFO` and exclude `/api/v1/health` & `/api/v1/readiness` noise from `observability_tracer` spans (already handled in `main.py`).
3. **Recommended Alarms:**
   - Host Memory `> 85%` (5 min) or Disk `/` `> 80%`.
   - `CPUCreditBalance < 50` (if burstable).
   - Repeated HTTP `5xx` or `/api/v1/readiness` failures.
   - Missing nightly backup success marker / backup job exit non-zero.
   - Billing Alarm / Budget Alert at `$25` and `$50/mo`.

---

## 17. Backup and Restore Strategy

- **Proposed RPO & RTO:**
  - **RPO:** **`24 hours`** (nightly automated backup; optional pre-deploy manual backup before every release).
  - **RTO:** **`30–60 minutes`** (launch fresh `t3a.medium` in `ap-southeast-2`, install Docker, pull/build images, restore `pg_dump -Fc` + `/app/data` tarball from S3, run `restore-verify-prod.sh`, attach Elastic IP).
- **Linux Backup Pipeline (`scripts/backup-prod.sh`, Stage 10.3):**
  1. Quiesce/drain or verify no stuck ingestion tasks (`celery inspect active`); optionally pause worker briefly during snapshot window if heavy writes exist.
  2. Run `pg_dump -Fc` of `copilot_db_prod` + `tar -czf` of `/app/data` (`uploads/`, `faiss/`, `bm25/`) into a staging dir.
  3. Generate `manifest.json` + `SHA256SUMS.txt` (same format as `scripts/backup.ps1`).
  4. Upload to private S3 bucket (`BlockPublicAccess=all`, SSE-S3 or SSE-KMS encrypted, Versioning enabled) under `s3://<bucket>/prod/<UTC_TS>/`.
  5. Apply S3 Lifecycle rules (`7` daily, `4` weekly, `3` monthly — noncurrent expiration `90d`) and verify locally first (`restore-verify-prod.sh` into a disposable DB).
- **Checkpoint & Telemetry Retention Readiness:** Stage 5 confirmed `backend/app/cli/inspect_retention.py` is read-only; keep automated pruning **disabled** initially and run `inspect_retention` monthly until growth warrants an approved TTL cleanup job protecting active/pending HITL checkpoints.

---

## 18. Deployment Sequence

### 16-Step Deployment Sequence (Stages 10.2–10.7)
1. **Infrastructure prep (10.2):** Provision `t3a.medium` in `ap-southeast-2`, `30 GB gp3` encrypted EBS, Elastic IPv4, Security Group (`80/443` only), IMDSv2 required, IAM instance profile, private S3 backup bucket.
2. **Secure access:** Connect via AWS SSM Session Manager (`aws ssm start-session`); harden `ufw` + `2 GiB` swapfile + unattended upgrades.
3. **Docker install:** Install Docker Engine + Docker Compose v2 plugin (`docker compose version`).
4. **Repository access:** Clone `work26mohit/ai-company-operations-copilot` (read-only deploy key or HTTPS) into `/opt/copilot/app`.
5. **Production env config:** Create `/opt/copilot/.env` (`chmod 600`) from `.env.production.example` with fresh generated `JWT_SECRET_KEY`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `INITIAL_ADMIN_PASSWORD`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TAVILY_API_KEY`, `APP_ENV=production`, `VITE_API_BASE_URL=/api/v1`, `BACKEND_CORS_ORIGINS=["https://smartcopilot-ai.duckdns.org"]`, `TRUST_PROXY_HEADERS=true`, `TRUSTED_PROXY_IPS=["172.28.0.0/24"]`, `TELEMETRY_PERSISTENCE_ENABLED=false` initially.
6. **Build production images:** Sequentially run `docker compose -f docker-compose.prod.yml build backend`, `worker`, `proxy` (with `VITE_API_BASE_URL=/api/v1`).
7. **Persistent storage init:** Create named/managed EBS volumes (`pgdata`, `redisdata`, `copilot_data`, `caddy_data`, `caddy_config`).
8. **Start data stores:** `docker compose -f docker-compose.prod.yml up -d postgres redis` and verify both healthy.
9. **Migration verification:** Run `docker compose -f docker-compose.prod.yml run --rm --no-deps backend alembic upgrade 0009_eval_observability`; confirm table count (`30`) and revision (`0009_eval_observability`).
10. **Initialize prod data & start app:** Enable `TELEMETRY_PERSISTENCE_ENABLED=true`, start `backend` -> wait healthy -> start `worker` -> wait healthy -> run `create_admin`, `seed_business_data`, and `sync_evaluation_datasets` (twice for idempotency).
11. **DNS & reverse proxy:** Point `smartcopilot-ai.duckdns.org` A record to Elastic IPv4; start `proxy` (`Caddyfile`).
12. **HTTPS verification:** Verify valid Let's Encrypt certificate, HTTP `:80` -> HTTPS `:443` redirect, HSTS, and static SPA load.
13. **Smoke testing:** Run read-only API health/readiness, employee + admin login, `HttpOnly` + `Secure` cookie flags, capabilities, safe tool test, KB upload/citation test, offline eval run, and `401`/`403` checks.
14. **Monitoring setup:** Configure CloudWatch Agent (`mem`, `disk`) + bounded log shipping + alarms + AWS Budgets alert.
15. **Backup verification:** Execute first `backup-prod.sh`, confirm encrypted S3 upload, and verify `restore-verify-prod.sh` against a disposable database.
16. **Portfolio readiness:** Finalize `README` / portfolio docs without exposing credentials or admin routes.

## 19. Rollback Strategy
- **Failed Image Build:** Keep previous tagged Docker image IDs (`copilot-backend:<prev-sha>`); do not replace running containers until `build` exits `0`.
- **Failed Migration:** Stop `backend`/`worker` before migrating; if migration fails mid-run, inspect transaction state and restore pre-migration `pg_dump -Fc` snapshot into a fresh DB (never run blind `alembic downgrade` or auto-restore).
- **Failed Health Check / Bad App Release:** `docker compose -f docker-compose.prod.yml up -d --no-deps` pinned to previous image tag; inspect `docker compose logs`.
- **Broken Frontend Deployment:** Rebuild/redeploy previous `frontend` static `dist` / `proxy` image tag cleanly (no DB changes involved).
- **Authentication / Cookie Failure:** Verify `APP_ENV=production`, `COOKIE_SECURE=true`, `VITE_API_BASE_URL=/api/v1`, Caddy `X-Forwarded-Proto`, and `TRUSTED_PROXY_IPS` subnet match; never disable CSRF or reuse detection.
- **Agent / Provider Failure:** Toggle `LLM_FALLBACK_ENABLED`, `RESEARCH_ENABLED=false`, or verify Redis connectivity and API key quotas; telemetry sink degrades gracefully without breaking core HTTP routes.
- **Storage Drift / Corruption:** Drain worker -> restore `/app/data` + paired `pg_dump -Fc` snapshot from last verified S3 backup, or run `reindex_user_documents_task` when PostgreSQL `document_chunks` remain intact.

---

## 20. Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| **Public `/auth/register` + Paid API Abuse** | Automated bots register accounts and drain Gemini/Groq/Tavily quotas | Decide `ALLOW_PUBLIC_REGISTRATION` policy (Stage 10.1), keep `RATE_LIMIT_FAIL_CLOSED=true`, enforce tight Redis IP/user limits + Tavily monthly cap + provider-console spend limits |
| **Spoofed `X-Forwarded-For` Bypassing Rate Limits** | Attackers forge IP headers to evade per-IP login rate limits | Configure Caddy `header_up X-Forwarded-For {remote_host}` + explicit `172.28.0.0/24` subnet in `TRUSTED_PROXY_IPS` |
| **Unbounded Docker Disk Fill (`json-file` logs / backups)** | EBS `30 GB` fills, crashing PostgreSQL and Caddy TLS writes | Configure `max-size: 20m, max-file: 5` on all Compose services + CloudWatch disk `> 80%` alarm + move backups off-host to S3 |
| **Burstable CPU Surplus Charges (`t3a`)** | Unexpected `$0.05/vCPU-hr` charges under sustained load | Set EC2 CPU credits to `Standard` (or alarm on `CPUCreditBalance < 50`) |
| **Building Images on Live 4 GiB Host** | Docker build CPU/RAM spikes degrade live requests | Build sequentially during low-traffic maintenance windows (or build images off-host / stop non-essential tasks temporarily) |

---

## 21. User Decisions Required Before Stage 10.1

Please confirm these architectural & account decisions before we proceed to **Stage 10.1 (Production Docker Hardening)**:

1. **Option A vs. Option B:** Confirm deploying on a dedicated **`t3a.medium`** (or `t3.medium`) EC2 instance in `ap-southeast-2` (~`$42–$48/mo`) rather than sharing the existing `KnowBase AI` EC2 (if you still want Option B considered, please share `KnowBase AI`'s EC2 instance type, RAM, free disk, and current `KnowBase AI` `Caddyfile`/container footprint).
2. **Public Portfolio Registration Policy:** For `https://smartcopilot-ai.duckdns.org`, do you want:
   - **(Recommended)** Public `POST /api/v1/auth/register` **disabled** in production (`ALLOW_PUBLIC_REGISTRATION=false`), with one curated read-limited/quota-capped demo employee account shared privately with recruiters, **OR**
   - Open self-registration enabled with strict per-IP/per-user rate limits and strict provider spending caps?
3. **DuckDNS Control:** Confirm you have access to update `smartcopilot-ai.duckdns.org` to the new AWS Elastic IPv4 in Stage 10.4.
4. **Tavily Monthly Cap & Demo Budget:** Confirm keeping `RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET=1000` (or lower, e.g., `200`, for a free-tier Tavily key) and setting provider-console hard spend limits on Gemini/Groq/Tavily.

---

## 22. Stage-by-Stage Implementation Checklist

- [x] **Stage 10.0:** Repository audit, production gap analysis, EC2 sizing, cost model, and `docs/phase10-production-architecture.md` *(Complete — Stop for Approval)*
- [ ] **Stage 10.1:** Production Docker hardening (`docker-compose.prod.yml`, multi-stage `frontend/Dockerfile`, `.env.production.example`, Redis `--requirepass`, `openapi_url=None` in prod, optional `ALLOW_PUBLIC_REGISTRATION` toggle, Caddyfile draft) + isolated regression tests
- [ ] **Stage 10.2:** AWS infrastructure provisioning (`ap-southeast-2` EC2 `t3a.medium`, encrypted `30 GB gp3`, Elastic IP, SG `80/443`, IMDSv2, IAM Role, private encrypted S3 bucket, SSM access)
- [ ] **Stage 10.3:** Persistent storage, EBS `/opt/copilot/data`, Linux `backup-prod.sh` -> S3 + `restore-verify-prod.sh` + S3 lifecycle rules
- [ ] **Stage 10.4:** Domain DNS (`smartcopilot-ai.duckdns.org` -> EIP), Caddy v2 HTTPS, HTTP->HTTPS redirect, `X-Forwarded-For` hygiene, secure cookie/CORS verification
- [ ] **Stage 10.5:** Production app deployment, `0009_eval_observability` DB init, admin bootstrap, synthetic business seed, dataset sync, `TELEMETRY_PERSISTENCE_ENABLED=true`
- [ ] **Stage 10.6:** CloudWatch Agent (`mem`, `disk`), bounded log shipping (`14–30d`), operational & billing alarms
- [ ] **Stage 10.7:** Production security & end-to-end functional smoke verification (TLS, auth/cookies, RBAC, RAG, Operations, HITL, Research, Evaluations, S3 restore test)
- [ ] **Stage 10.8:** Final deployment documentation, portfolio runbook, and recruiter demo guide
