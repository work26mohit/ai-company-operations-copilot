# AI Company Operations Copilot – Agentic AI Platform

> **Project Status: Phase 9 Complete (Evaluation, Observability & AI Quality Monitoring)**  
> Phases 0–9 (Auth/RBAC/Dashboard, Document Ingestion & Hybrid FAISS+BM25+RRF Retrieval, LiteLLM Gateway with Gemini/Groq Routing, Grounded Knowledge Assistant RAG with Verified Citations, Business Operations Agent with Read-Only Lookups + Approval-Gated Write Tools, Persistent LangGraph Checkpointing & HITL Approvals, Multi-Step Research Agent with Tavily Web Search, Security Guardrails / Rate Limiting / Runtime Reliability, and Phase 9 Structured Observability, Deterministic 44-Case Offline Evaluation, PostgreSQL Persistence `0009_eval_observability`, Admin Analytics/Tracing Dashboard, Monthly Tavily Budget & Retention Dry-Run Tooling) are implemented. Phase 10 (AWS Deployment) remains **Planned**.

**Developer:** Mohit Marwal  
**Repository:** https://github.com/work26mohit/ai-company-operations-copilot  
**Planned Live Domain:** https://smartcopilot-ai.duckdns.org  

---

## 1. Project Overview

**AI Company Operations Copilot** is a production-oriented Agentic AI platform designed to combine enterprise knowledge retrieval, controlled operational tool execution, human-in-the-loop (HITL) approvals, and structured multi-step research on a unified, auditable architecture.

---

## 2. Features Status

### Implemented (Phases 1–8)
- **FastAPI Modular Monolith & Celery Worker:** Layered `api/v1/routes/`, `services/`, `repositories/`, `models/`, `schemas/`, `retrieval/`, `integrations/search/`, `llm/`, `agents/`, `tools/`, `workers/`, `dependencies/`, `core/`, `db/`, `cli/`.
- **PostgreSQL + Alembic:** SQLAlchemy 2.x async engine + sync worker sessions (`psycopg` v3), migrations `0001_initial_auth` through `0007_research_reports` (`conversations`, `conversation_messages`, `approval_requests`, `approval_audit_logs`, `research_reports`, `research_sources`, composite owner-integrity FKs, `source_approval_id` idempotency columns, and Phase 7 telemetry columns on `agent_runs`), plus LangGraph-managed checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`).
- **Document Ingestion & Hybrid Retrieval (Phase 2 / 2.1 / 3.2):** Secure upload (`PDF`, `DOCX`, `CSV`, `TXT`), Celery/Redis ingestion worker (`--concurrency=1 --prefetch-multiplier=1 --max-tasks-per-child=25`), `GeminiEmbeddingProvider` (`gemini-embedding-001`, 768d), per-user isolated FAISS `IndexIDMap2(IndexFlatIP)` + JSON-backed `BM25Okapi` with bounded LRU caching combined via Reciprocal Rank Fusion (RRF), atomic index persistence, and strict user isolation.
- **LiteLLM Gateway & LangGraph Checkpointed Orchestration (Phase 3–6):**
  - In-process `LiteLLMGateway` over `ChatLiteLLM` (`langchain-litellm`) with Gemini primary (`gemini/gemini-3.5-flash-lite`), Groq fallback (`groq/openai/gpt-oss-20b`), `LITELLM_LOCAL_MODEL_COST_MAP=True`, async non-blocking startup prewarm, capability-aware parameter omission, and single-layer bounded retries (`litellm.num_retries = 0`).
  - Durable LangGraph `StateGraph` backed by `AsyncPostgresSaver` (`langgraph-checkpoint-postgres==3.3.0`) inside FastAPI lifespan, async Redis per-thread locking (`lock:thread:{thread_id}`), bounded multi-turn context windowing (`trim_conversation_messages`), and explicit step/tool/result/concurrency/deadline limits.
  - Controlled `ToolRegistry` enforcing `action_classification` (`11` `read_only` tools + `2` `approval_required` tools blocked from direct execution), RBAC, server-injected `ToolExecutionContext`, and Pydantic validation.
- **Knowledge Assistant (Agentic RAG with Verified Citations — Phase 4):** Dedicated Knowledge workflow with `<untrusted_evidence>` delimiter sanitization and live PostgreSQL chunk/ownership citation verification.
- **Business Operations Agent & HITL Approvals (Phases 5–6):**
  - Relational business schema (`Customer`, `Order`, `OrderItem`, `Invoice`, `Payment`, `SupportTicket`, `Refund`) with `Numeric(12, 2)` Decimal math, `BusinessAccessScope` isolation, deterministic `RefundEligibilityService`, and repeatable CLI seed (`python -m app.cli.seed_business_data --owner-email <email> [--ref-prefix P6T-]`).
  - 8 read-only business tools + 2 approval-gated write tools (`request_refund`, `create_support_ticket`) routing through LangGraph `interrupt()` / `Command(resume=...)` (`validate_action_proposal -> prepare_approval_request -> await_human_approval -> validate_approval_decision -> revalidate_business_action -> execute_approved_action -> format_action_result`).
  - Separation of duties (`requester != approver`, Admin decide, owner cancel), `APPROVAL_EXPIRATION_HOURS=24`, PostgreSQL `FOR UPDATE` + `source_approval_id` uniqueness idempotency, immutable `approval_audit_logs`, and `POST /api/v1/approvals/{id}/recover`.
- **Multi-Step Research Agent (Phase 7):**
  - Async `TavilySearchProvider` (`https://api.tavily.com/search`, shared lifespan `httpx.AsyncClient`, `basic` depth only, explicit `1.0` credit/attempt accounting, sensitive-query blocking before outbound calls, per-run `research_max_search_calls=4` and bounded concurrency caps).
  - Multi-step LangGraph subflow (`initialize_research -> plan_research -> validate_research_plan -> execute_research_searches -> normalize_research_evidence -> assess_evidence_coverage -> [refine_search_queries loop] -> generate_research_report -> validate_research_citations -> format_final_response` plus contextual `answer_research_followup` with `0` extra searches).
  - Canonical URL deduplication (`SRC-1..N`), delimiter sanitization (`<untrusted_external_evidence>`), server-side `SRC-*` citation validation, PostgreSQL `research_reports`/`research_sources` persistence (`GET /api/v1/research`, `/api/v1/research/{id}`, `/api/v1/research/{id}/sources`) with strict per-user isolation (`404` to other users and admins), and `research_max_execution_seconds=120`.
- **Frontend UI (Phases 1–7):** Auth/Dashboard, Knowledge Base (`/knowledge`), Operations Explorer (`/operations`), Persistent Conversations & AI Assistant (`/assistant`, `/conversations`), Human Approvals Queue (`/approvals`), and Research Workspace (`/research` + shared `ResearchReportViewer`).
- **Redis & Auth Security:** `GET /api/v1/health`, Argon2id password hashing, PyJWT access tokens in memory, `HttpOnly` refresh token rotation + reuse detection, CSRF + Origin validation, and `python -m app.cli.create_admin`.

- **Security, AI Guardrails & Runtime Reliability (Phase 8):**
  - Centralized `app/security/` policy engine (`GuardrailDecision`, NFKC & zero-width input sanitization, repetition-abuse defense, secret & direct prompt injection blocking without falsely blocking security education, untrusted delimiter stripping, context-aware PII & Luhn payment-card redaction preserving committed `ORD-*`/`REF-*`/`TKT-*` & `EV-*`/`SRC-*` refs, outbound URL-decoded search query filtering, and `SecurityEvent` audit persistence in `0008_security_guardrails`).
  - Atomic Lua Redis rate limiting (`429` + `Retry-After`) across auth, uploads, agent runs, research, and approvals; per-user hourly (`40`) & global daily (`250`) Tavily search budgets; fail-closed `503` when Redis security controls are unavailable; `SecurityHeadersMiddleware` + `MAX_REQUEST_BODY_BYTES` (`413`).
  - Runtime reliability hardening: `AIRuntimeReadinessManager` (`GET /api/v1/readiness`), bounded `asyncio.wait` executor-timeout containment in `LiteLLMGateway`, `AsyncConnectionPool` acquire timeouts (`10.0s`) + health checks, atomic Redis lock renewal (`_RENEW_IF_MATCH_LUA`), workflow-specific `60s`/`120s` execution deadlines without clock resets, `pending_reconciliation` safe approval timeout handling, graceful `stop_grace_period: 15s`, and Admin-only Security Overview on `/dashboard` + `/api/v1/security/{summary,events}`.

- **Evaluation, Observability & Quality Monitoring (Phase 9):**
  - Hierarchical `ObservabilityTracer` (`request_id`, `trace_id`, `span_id`, `parent_span_id`, `agent_run_id`, `invocation_id`), retry/fallback/cancellation accounting without double counting or `0`-for-`null` coercion, non-blocking `PostgresTelemetrySink` (`llm_usage_events`), and optional disabled-by-default `LangfuseAdapter`.
  - Versioned 44-case offline synthetic evaluation framework (`copilot_knowledge_eval`, `copilot_operations_and_hitl_eval`, `copilot_research_eval`, `copilot_security_eval`) with Tier 1 deterministic + Tier 2 heuristic metrics, PostgreSQL lease/heartbeat execution (`0009_eval_observability`), Admin APIs (`/api/v1/evaluations/{datasets,runs,analytics/*,telemetry/events}`), and Admin-only `/evaluations` 6-tab React dashboard (`Overview`, `LLM Usage`, `RAG Quality`, `Agent Performance`, `Evaluation Runs`, `Tracing`).
  - Atomic UTC monthly Tavily credit budget (`RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET`), configurable Redis socket timeouts + `health_check_interval`, and read-only retention inspection CLI (`python -m app.cli.inspect_retention`).

### Planned (Phase 10 — Not Yet Implemented)
- **Phase 10:** Production Docker hardening, Nginx TLS & AWS EC2 deployment

---

## 3. Technology Stack

- **Backend (Implemented):** Python 3.12, FastAPI `0.166.0`, Pydantic `2.14.4`, `pydantic-settings` `2.16.4`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, `psycopg` `3.3.10`, Redis `8.2.0`, Celery `5.7.0`, PyJWT `2.15.1`, `pwdlib[argon2]` `0.4.2`, `google-genai` `3.9.0`, `faiss-cpu` `1.16.1`, `rank-bm25` `0.2.2`, `pypdf` `7.3.1`, `python-docx` `1.2.0`, `numpy` `2.5.5`, `litellm` `1.113.1`, `langchain-core` `1.9.3`, `langgraph` `1.3.1`, `langgraph-checkpoint-postgres` `3.3.0`, `langchain-litellm` `0.12.0`, Uvicorn `0.56.0`
- **Frontend (Implemented):** React 19, Vite 6, TypeScript 5.8, Tailwind CSS v4, React Router v7, Axios, Lucide React
- **Testing & Linting (Implemented):** `pytest`, `pytest-asyncio`, `httpx`, `ruff`, `mypy`, Vitest, React Testing Library
- **Infrastructure (Phase 8 Dev):** Docker, Docker Compose (`postgres`, `redis`, `backend`, `worker`, `frontend`), PostgreSQL 16 Alpine, Redis 7 Alpine
- **Planned (Phases 9–10):** Ragas, Langfuse, Nginx, AWS EC2

---

## 4. Prerequisites

- Docker Desktop / Engine with Docker Compose v2+
- Python 3.12+ (for local non-Docker dev/tooling)
- Node.js 22+ & npm 10+ (for local frontend dev/testing)
- Git

---

## 5. Setup & Running Locally (Docker Compose)

### 1. Configure Environment Variables
Copy `.env.example` to `.env` and replace all `CHANGE_ME_*` placeholders (never commit `.env`):
```powershell
Copy-Item .env.example .env
# Generate a strong JWT secret:
python -c "import secrets; print(secrets.token_urlsafe(48))"
```
> **Port Note:** Default ports are `8000` (backend) and `5173` (frontend). If port `8000` is already occupied on your machine, set `BACKEND_PORT=8001` and `VITE_API_BASE_URL=http://localhost:8001/api/v1` in `.env`.

### 2. Start Services
```powershell
docker compose up -d --build
```

### 3. Run Database Migrations
```powershell
docker compose exec backend alembic upgrade head
docker compose exec backend alembic current
```

### 4. Bootstrap Initial Administrator
Ensure `INITIAL_ADMIN_EMAIL`, `INITIAL_ADMIN_FULL_NAME`, and `INITIAL_ADMIN_PASSWORD` are set in `.env`, then run:
```powershell
docker compose exec backend python -m app.cli.create_admin
```

### 5. Access the Application
- **Frontend UI:** `http://localhost:5173`
- **Backend OpenAPI Docs (non-production):** `http://localhost:8000/docs` (or `:8001/docs` if overridden)
- **Health Endpoint:** `http://localhost:8000/api/v1/health`

---

### 6. Isolated Tests, Backups & Interactive Account Recovery

**Provision dedicated test isolation once (never touches `.env`):**
```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup-test-isolation.ps1
```

**Run full isolated verification sequentially:**
```powershell
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite all
```

**Local backups & isolated restore verification:**
```powershell
powershell -ExecutionPolicy Bypass -File scripts/backup.ps1 -Label manual
powershell -ExecutionPolicy Bypass -File scripts/restore-verify.ps1 -BackupDir backups/<BACKUP_DIR>
```

**Backend unit tests / lint / typecheck (optional local `.venv`):**
```powershell
cd backend
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
.venv\Scripts\ruff.exe check app tests
.venv\Scripts\mypy.exe app tests
.venv\Scripts\pytest.exe tests/unit -v
```

**Frontend typecheck / tests / build:**
```powershell
cd frontend
npm ci
npm run typecheck
npm run test
npm run build
```

---

## 7. Documentation Index

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — Target system architecture & Phase 0–10 design
- [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) — Phase-by-phase roadmap
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) — Environment, pinned dependencies & local workflows
- [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md) — Environment variable specification
- [docs/DATABASE.md](docs/DATABASE.md) — Database schema & Alembic migrations
- [docs/API.md](docs/API.md) — Implemented Phase 1–8 REST API reference
- [docs/SECURITY.md](docs/SECURITY.md) — Implemented security controls & threat mitigations
- [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) — 23-scenario AI & platform threat model
- [docs/TESTING.md](docs/TESTING.md) — Test strategy, commands & Phase 1–8 verified results
- [docs/phase9-architecture.md](docs/phase9-architecture.md) — Phase 9 observability & evaluation architecture
- [docs/phase9-evaluation-guide.md](docs/phase9-evaluation-guide.md) — Admin evaluation & analytics dashboard user guide
- [docs/phase9-observability-guide.md](docs/phase9-observability-guide.md) — Tracing, telemetry API, Langfuse/Ragas compatibility, Tavily monthly budget & retention guide
- [docs/phase9-results.md](docs/phase9-results.md) — Phase 9 Stage 5 offline evaluation & verification summary
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Lightweight production & EC2 (`2 GB` vs `4 GB`) architecture
- [docs/DECISIONS.md](docs/DECISIONS.md) — Architecture Decision Records (ADRs)
- [CHANGELOG.md](CHANGELOG.md) — Phase changelog
