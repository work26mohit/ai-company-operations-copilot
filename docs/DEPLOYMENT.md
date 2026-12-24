# Lightweight Production & EC2 Deployment Plan

> **Pre-Deployment Gate:** No AWS resources have been provisioned or modified during Phases 0–3.2. Production EC2 deployment executes in **Phase 10** only after infrastructure sizing and monthly cost estimates are explicitly approved.

## 1. Lightweight Production Architecture (No Kubernetes, No Vite Dev Server)

For `https://smartcopilot-ai.duckdns.org`, production replaces development hot-reload servers and test tooling with a minimal 5-container Docker Compose stack:

```
Internet (HTTPS :443 / :80 ACME)
   │
   ▼
[ Nginx or Caddy Reverse Proxy ]  (TLS termination + serves compiled React static dist/)
   │   ├── /            ──► Static files (/usr/share/nginx/html from `vite build`)
   │   └── /api/v1/*    ──► http://backend:8000 (internal Docker bridge network)
   │
   ▼
[ backend: FastAPI + Uvicorn (target: runtime, --reload disabled) ]
   ├── Async SQLAlchemy (DB_POOL_SIZE=5, DB_MAX_OVERFLOW=5, pool_recycle=1800)
   ├── Non-blocking LiteLLM prewarm + bounded concurrency semaphore (AGENT_MAX_CONCURRENT_RUNS=4)
   ├── Single-thread FAISS / OpenMP / BLAS (`FAISS_NUM_THREADS=1`, LRU index cache = 16)
   ├── Local/Private File & Vector Volumes (`copilot_data:/app/data`)
   └── External APIs: Gemini (`gemini-embedding-001`, `gemini-3.5-flash-lite`), Groq (`openai/gpt-oss-20b`)
   │
   ├──► [ postgres:16-alpine ] (`pgdata`, `shared_buffers=128MB`, `max_connections=50`, internal-only)
   ├──► [ redis:7-alpine ] (`--maxmemory 192mb --maxmemory-policy noeviction`, internal-only)
   └──► [ worker: Celery ] (`target: runtime`, `--concurrency=1 --max-tasks-per-child=25`, stdlib healthcheck)
```

### Mandatory Production Exclusions
Production images (`backend/Dockerfile` `target: runtime`, Nginx/Caddy static frontend build) **must not** run:
- Vite dev server (`vite` / Node.js dev server),
- `uvicorn --reload` (`WatchFiles`),
- `pytest`, `mypy`, `ruff`, or `vitest` test runners.

---

## 2. Measured Baseline vs. EC2 Sizing Evaluation (`2 GB` vs. `4 GB`)

### Verified Docker Runtime Footprint (Measured in Development Stack, Phase 3.2)

| Container | Post-Phase 3.2 Idle RAM | Post-Phase 3.2 Active Load RAM | Configured Limit (`docker-compose.yml`) |
|---|---:|---:|---|
| `backend` (dev `--reload`) | `47.0 MiB` (cold) – `~177 MiB` (warm) | `176.8 MiB` (`~443 MiB` peak before GC/reclaim) | `1.5` CPU / `768m` RAM |
| `worker` (`--concurrency=1`) | `136.3 MiB` | `171.2 MiB` | `1.0` CPU / `768m` RAM |
| `postgres:16-alpine` | `31.9 MiB` | `37.4 MiB` | `0.75` CPU / `512m` RAM |
| `redis:7-alpine` | `12.8 MiB` | `13.2 MiB` (`maxmemory 192mb`, `noeviction`) | `0.25` CPU / `256m` RAM |
| `frontend` (`vite dev` dev-only) | `64.4 MiB` | `65.1 MiB` (`252.9 MiB` only if `vitest` ran inside) | `0.5` CPU / `256m` RAM |
| **Total 5-Container Runtime** | **`~292 MiB`** | **`~464–740 MiB` (without `vitest`)** | **Fits inside ~2.56 GiB sum** |

*(In production, serving static assets via Nginx/Caddy uses `~8–20 MiB` instead of `65 MiB` Node/Vite dev server, and removing `--reload` WatchFiles saves another `~30–50 MiB` on `backend`.)*

### Feasibility Evaluation

| EC2 Option | Specs (vCPU / RAM) | Feasibility Assessment | Trade-Offs & Recommendations |
|---|---|---|---|
| **Option A: `2 GB` RAM** (e.g., `t3.small` / `t4g.small` or `t3a.small`) | 2 vCPU / **2 GiB RAM** | **Feasible for low-concurrency MVP / portfolio demo** (~1–4 active users) **if** OS overhead (`~350–450 MiB`) + swap (`1–2 GB` swapfile on EBS) are accounted for, `FAISS_NUM_THREADS=1`, Celery `--concurrency=1`, `--max-tasks-per-child=25`, Nginx static frontend (`~15 MiB`), and external APIs (Gemini/Groq) are used instead of local models. | Tight safety margin during bursts (`backend` warm ~350–440 MiB + `worker` ~180–250 MiB + `postgres` ~64–128 MiB + `redis` ~20–64 MiB + OS ~400 MiB = `~1.0–1.3 GiB` active, leaving ~`700 MiB` buffer). Concurrent large PDF uploads or large per-user FAISS growth can exhaust RAM without swap or OOM protection. **Never run builds/tests directly on a 2 GB host while serving traffic.** |
| **Option B: `4 GB` RAM (Recommended for Production)** (e.g., `t3.medium` / `t4g.medium`) | 2 vCPU / **4 GiB RAM** | **Comfortably Feasible & Recommended** for stable multi-user production (`backend` `768m`–`1g`, `worker` `768m`, `postgres` `512m`–`768m`, `redis` `256m`, Nginx `64m`, OS `~400 MiB` + `~1.5+ GiB` page cache/headroom). | Absorbs concurrent document ingestions, larger PostgreSQL shared buffers, FAISS index growth, Docker image builds/restarts, and Ragas evaluation bursts without risking OOM kills. |

---

## 3. Recommended Production `docker-compose.prod.yml` Profile (Planned Phase 10)

When Phase 10 builds production images (`backend/Dockerfile` `target: runtime`, static frontend build copied into Nginx/Caddy):

- **Reverse Proxy (`nginx:1.27-alpine` or `caddy:2-alpine`):** `cpus: 0.25`, `mem_limit: 64m` (serves `frontend/dist/`, proxies `/api/*` to `backend:8000`, terminates HTTPS).
- **`backend` (`target: runtime`, `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1`):** `cpus: 1.5` (or `1.0` on 2 vCPU shared host), `mem_limit: 768m` (`1g` on 4 GB EC2), `LITELLM_LOCAL_MODEL_COST_MAP=True`, `LLM_PREWARM_ON_STARTUP=true`, `AGENT_MAX_CONCURRENT_RUNS=4`, `DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=5`.
- **`worker` (`target: runtime`, `celery -A app.workers.celery_app:celery_app worker --loglevel=info --concurrency=1 --max-tasks-per-child=25`):** `cpus: 1.0`, `mem_limit: 768m`, `WORKER_DB_POOL_SIZE=2`, `WORKER_DB_MAX_OVERFLOW=2`, stdlib Python healthcheck (`30s` interval).
- **`postgres:16-alpine`:** `cpus: 0.75`, `mem_limit: 512m`, `shared_buffers=128MB`, `max_connections=50` (accommodating backend async SQLAlchemy pool `5+5`, backend `CheckpointManager` pool `1–4`, and worker pool `2+2`).
- **`redis:7-alpine`:** `cpus: 0.25`, `mem_limit: 256m`, `--maxmemory 192mb --maxmemory-policy noeviction`.

> **Phase 6 Note:** `AsyncPostgresSaver` runs exclusively inside the `backend` API container (`CHECKPOINT_POOL_MIN_SIZE=1`, `CHECKPOINT_POOL_MAX_SIZE=4`), keeping total post-load 5-container development RAM at `813.0 MiB` (`backend-1` `406.7 MiB / 768 MiB`, `worker-1` `141.3 MiB / 768 MiB`) and adding negligible `~0.83 MiB` checkpoint storage footprint across verification runs.
>
> **Phase 7 Note:** Phase 7 adds `research_reports` and `research_sources` (`0007_research_reports`), a shared lightweight `httpx.AsyncClient` in FastAPI `lifespan` for `TavilySearchProvider` (`RESEARCH_MAX_CONCURRENT_SEARCHES=2`, `RESEARCH_GLOBAL_MAX_CONCURRENT_SEARCHES=4`), and `RESEARCH_MAX_EXECUTION_SECONDS=120` + `RESEARCH_MAX_REPORT_TOKENS=4096`. Steady post-load 5-container development memory remains **`~801.5 MiB`** (`backend-1` `415.6 MiB / 768 MiB`, `worker-1` `179.7 MiB / 768 MiB`, `frontend-1` `105.8 MiB / 256 MiB`, `postgres-1` `91.5 MiB / 512 MiB`, `redis-1` `8.94 MiB / 256 MiB`) with `0` OOMs/restarts. Ensure production `.env` includes `TAVILY_API_KEY` if Research workflows are enabled (and `RESEARCH_MAX_EXECUTION_SECONDS=120` / `RESEARCH_MAX_REPORT_TOKENS=4096` if overriding defaults) alongside Nginx proxy read timeout (`>= 135s`) for `/api/v1/agents/run`.
>
> **Phase 8 Note (Security & Runtime Reliability):** Phase 8 adds `security_events` (`0008_security_guardrails`), `GET /api/v1/readiness`, `GET /api/v1/security/{summary,events}`, atomic Redis rate limits & Tavily quotas, `MAX_REQUEST_BODY_BYTES=1048576` (`client_max_body_size` in Nginx should align with `MAX_UPLOAD_SIZE_MB`), `CHECKPOINT_ACQUIRE_TIMEOUT_SECONDS=10.0` with connection health checks, and `stop_grace_period: 15s`. In production behind Nginx/Cloudflare, enable `TRUST_PROXY_HEADERS=true` and set `TRUSTED_PROXY_IPS` strictly to the Docker proxy IP/CIDR. Final post-Phase 8 5-container RAM stays at **`~779.3 MiB`** with `0` OOMs/restarts.
>
> **Pre-Production Checkpoint Retention Gate (Phase 6.1):** No automated TTL pruning runs on `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` yet. Before production deployment, schedule a bounded retention cleanup targeting only `archived` conversations (and stateless expired threads) strictly outside `approval_requests.status IN ('pending', 'approved', 'executing')` so recoverable HITL workflows are never truncated.

## 4. Minimum Estimated EC2 Requirements Summary
- **Minimum Demo / MVP:** `2 vCPU`, **`2 GiB` RAM** + `20–30 GB gp3 EBS` (`1–2 GB` swap recommended) — *estimates only; benchmark before public traffic*.
- **Recommended Production Baseline:** `2 vCPU`, **`4 GiB` RAM** + `30 GB gp3 EBS` — comfortable memory headroom for concurrent ingestion, agent workflows, and OS cache.
- **Security:** Expose only ports `443` / `80` (and restricted `22`); keep `5432` (PostgreSQL) and `6379` (Redis) internal to Docker only.
