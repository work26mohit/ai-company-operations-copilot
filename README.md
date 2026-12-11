# AI Company Operations Copilot – Agentic AI Platform

> **Project Status: Phase 3 Complete (LiteLLM Gateway, LangChain, LangGraph Foundation & AI Assistant UI)**  
> Phases 0–3 (Auth/RBAC/Dashboard, Document Ingestion & Hybrid FAISS+BM25+RRF Retrieval, LiteLLM Gateway with Gemini/Groq Routing, Stateful/Typed LangGraph Foundation & Telemetry, Safe Demo Tools, and AI Assistant UI) are implemented. Phases 4–10 remain **Planned**.

**Developer:** Mohit Marwal  
**Repository:** https://github.com/work26mohit/ai-company-operations-copilot  
**Planned Live Domain:** https://smartcopilot-ai.duckdns.org  

---

## 1. Project Overview

**AI Company Operations Copilot** is a production-oriented Agentic AI platform designed to combine enterprise knowledge retrieval, controlled operational tool execution, human-in-the-loop (HITL) approvals, and structured multi-step research on a unified, auditable architecture.

---

## 2. Features Status

### Implemented (Phases 1–3)
- **FastAPI Modular Monolith & Celery Worker:** Layered `api/v1/routes/`, `services/`, `repositories/`, `models/`, `schemas/`, `retrieval/`, `llm/`, `agents/`, `tools/`, `workers/`, `dependencies/`, `core/`, `db/`.
- **PostgreSQL + Alembic:** SQLAlchemy 2.x async engine + sync worker sessions (`psycopg` v3), migrations `0001_initial_auth` (`users`, `refresh_tokens`), `0002_documents_and_chunks` (`documents`, `document_chunks`, `document_chunks_faiss_id_seq`), and `0003_agent_telemetry` (`agent_runs`, `tool_executions`).
- **Document Ingestion & Hybrid Retrieval (Phase 2 / 2.1):** Secure upload (`PDF`, `DOCX`, `CSV`, `TXT`), Celery/Redis ingestion worker, `GeminiEmbeddingProvider` (`gemini-embedding-001`, 768d), per-user isolated FAISS `IndexIDMap2(IndexFlatIP)` + JSON-backed `BM25Okapi` combined via Reciprocal Rank Fusion (RRF), atomic index persistence, and strict user isolation.
- **LiteLLM Gateway & LangGraph Foundation (Phase 3):**
  - In-process `LiteLLMGateway` over `ChatLiteLLM` (`langchain-litellm`) with Gemini primary (`gemini/gemini-3.5-flash-lite`), Groq fallback (`groq/openai/gpt-oss-20b`), `LITELLM_LOCAL_MODEL_COST_MAP=True`, `litellm.drop_params = True`, single-layer bounded retries (`litellm.num_retries = 0`), capability checks, and structured output validation + bounded repair (`IntentClassification`).
  - Stateless LangGraph `StateGraph` (`validate_input -> classify_intent -> conditional routing -> generate_response / execute_tools / handle_unavailable_intent / handle_error -> format_final_response`) enforcing max steps, max tool calls, max input length, and workflow execution timeout.
  - Controlled `ToolRegistry` enforcing explicit allowlists, RBAC, Pydantic validation, timeouts, and safe read-only Phase 3 tools (`calculate`, `get_current_datetime`, `get_platform_capabilities`).
  - Authenticated `/api/v1/agents/{capabilities,run,runs,runs/{run_id}}` endpoints with strict run ownership and non-sensitive telemetry (zero raw prompts or hidden CoT stored).
- **Frontend UI (Phase 1–3):** Auth/Dashboard, Knowledge Base Upload & Hybrid Search (`/knowledge`), and AI Assistant (`/assistant`) showing provider/model metadata, token usage, execution duration, and tool execution summaries.
- **Redis & Auth Security:** `GET /api/v1/health`, Argon2id password hashing, PyJWT access tokens in memory, `HttpOnly` refresh token rotation + reuse detection, CSRF + Origin validation, and `python -m app.cli.create_admin`.

### Planned (Phases 4–10 — Not Yet Implemented)
- **Phase 4:** Grounded Knowledge Assistant with RAG citations
- **Phase 5:** Operations Agent & controlled business action tools
- **Phase 6:** Persistent LangGraph checkpointing (`AsyncPostgresSaver`), multi-turn conversations, & Human Approvals (HITL)
- **Phase 7:** Research Agent
- **Phase 8:** Prompt-injection & PII guardrails, Redis rate limiting, expanded audit logs
- **Phase 9:** Ragas evaluation & Langfuse / CloudWatch observability
- **Phase 10:** Production Docker hardening, Nginx TLS & AWS EC2 deployment

---

## 3. Technology Stack

- **Backend (Implemented):** Python 3.12, FastAPI `0.166.0`, Pydantic `2.14.4`, `pydantic-settings` `2.16.4`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, `psycopg` `3.3.10`, Redis `8.2.0`, Celery `5.7.0`, PyJWT `2.15.1`, `pwdlib[argon2]` `0.4.2`, `google-genai` `3.9.0`, `faiss-cpu` `1.16.1`, `rank-bm25` `0.2.2`, `pypdf` `7.3.1`, `python-docx` `1.2.0`, `numpy` `2.5.5`, `litellm` `1.113.1`, `langchain-core` `1.9.3`, `langgraph` `1.3.1`, `langchain-litellm` `0.12.0`, Uvicorn `0.56.0`
- **Frontend (Implemented):** React 19, Vite 6, TypeScript 5.8, Tailwind CSS v4, React Router v7, Axios, Lucide React
- **Testing & Linting (Implemented):** `pytest`, `pytest-asyncio`, `httpx`, `ruff`, `mypy`, Vitest, React Testing Library
- **Infrastructure (Phase 3 Dev):** Docker, Docker Compose (`postgres`, `redis`, `backend`, `worker`, `frontend`), PostgreSQL 16 Alpine, Redis 7 Alpine
- **Planned (Phases 4–10):** `langgraph-checkpoint-postgres`, Ragas, Langfuse, Nginx, AWS EC2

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

## 6. Running Without Docker (Optional Local Tooling)

**Backend unit tests / lint / typecheck:**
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
- [docs/API.md](docs/API.md) — Implemented Phase 1–3 REST API reference
- [docs/SECURITY.md](docs/SECURITY.md) — Implemented security controls & threat mitigations
- [docs/TESTING.md](docs/TESTING.md) — Test strategy, commands & Phase 1–3 test results
- [docs/DECISIONS.md](docs/DECISIONS.md) — Architecture Decision Records (ADRs)
- [CHANGELOG.md](CHANGELOG.md) — Phase changelog
