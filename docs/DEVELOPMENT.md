# Development Guide & Dependency Plan

> **Status:** Phase 0 Planning Document. No packages are installed and no source code exists yet.

---

## 1. Audited Local Development Environment

Verified on `2026-12-10`:

| Tool | Audited Status | Observed Version / Details | Action Required Before Phase 1 |
|---|---|---|---|
| **Operating System** | Available | Windows 10 Home Single Language (`10.0.19045`, 64-bit) | None |
| **Python** | Available | `3.12.6` (`C:\Python312\python.exe`) | Create project venv in Phase 1 |
| **pip / uv** | Available | `pip 24.2`, `uv 0.13.12` | Use `uv` or `venv` + `pip` in Phase 1 |
| **Node.js / npm** | Available | Node `v22.12.0`, npm `10.9.0` | None |
| **Git** | Available | `git version 2.46.0.windows.1` | Initialize repo (`git init`) & verify GitHub remote in Phase 1 |
| **Docker & Compose** | Installed, **Daemon Stopped** | Docker `29.10.1`, Compose `v5.8.1` (`dockerDesktopLinuxEngine` pipe not running) | **Start Docker Desktop** before Phase 1 DB work |
| **PostgreSQL (native)** | Not installed locally | `psql` not found on PATH / no Postgres Windows service | Will run via **Docker Compose** (recommended) |
| **Redis (native)** | Not installed locally | `redis-server` not found on PATH / no Redis Windows service | Will run via **Docker Compose** (recommended) |

---

## 2. Exact Commands to Verify the Current Environment

Run these in PowerShell 5.1 from `f:\ai-company-operations-copilot`:

```powershell
python --version
uv --version
node --version
npm --version
git --version
docker --version
docker compose version
docker info --format '{{.ServerVersion}}'
```

---

## 3. Dependency Plan (To Be Pinned in Phase 1+)

All dependencies will be **pinned to exact compatible versions** in `backend/pyproject.toml` (`uv.lock` / `requirements.txt`) and `frontend/package-lock.json` as each phase introduces them.

### A. Backend Core & Database

| Library | Purpose | Why Needed | Compatibility & Notes | Status |
|---|---|---|---|---|
| `fastapi` | Web API framework | Async REST/SSE endpoints, OpenAPI, DI | Pin compatible `0.115+` / `0.16x` release with Starlette & Pydantic v2 | **Mandatory** |
| `uvicorn[standard]` | ASGI server | Runs FastAPI in dev & Docker | Standard ASGI runtime | **Mandatory** |
| `pydantic` & `pydantic-settings` | Validation & env config | Request/response, tool schemas, typed settings | Pydantic v2 required by FastAPI & LangChain 1.x | **Mandatory** |
| `sqlalchemy` | ORM & query builder | Typed async models, repositories, transactions | SQLAlchemy 2.x with `psycopg` v3 dialect | **Mandatory** |
| `alembic` | DB migrations | Versioned schema evolution | Uses SQLAlchemy sync engine URL (`postgresql+psycopg://`) | **Mandatory** |
| `psycopg[binary,pool]` | PostgreSQL driver | Single driver for SQLAlchemy (sync/async) **and** `langgraph-checkpoint-postgres` | Eliminates needing both `psycopg2` and `asyncpg` | **Mandatory** |
| `redis` | Async Redis client | Rate limiting, short-lived caching, locks | Official `redis.asyncio` client | **Mandatory** |
| `python-multipart` | Multipart form parsing | Required by FastAPI for document file uploads | Lightweight standard FastAPI extra (Phase 2) | **Mandatory** |

### B. Security & Authentication

| Library | Purpose | Why Needed | Compatibility & Notes | Status |
|---|---|---|---|---|
| `pyjwt[crypto]` | JWT creation/verification | Stateless access tokens & token validation | Lighter & better maintained than `python-jose` | **Mandatory** |
| `pwdlib[argon2]` | Password hashing | Modern Argon2id hashing | **Replaces `passlib`**, which is unmaintained and breaks with modern `bcrypt` on Python 3.12+ | **Mandatory** |

### C. Agentic Orchestration & LLM Gateway

| Library | Purpose | Why Needed | Compatibility & Notes | Status |
|---|---|---|---|---|
| `langgraph` | Agent workflow engine | Stateful graphs, conditional routing, `interrupt()` HITL | Primary orchestrator (`1.x` series) | **Mandatory** |
| `langgraph-checkpoint-postgres` | Persistent agent memory | Stores graph checkpoints in PostgreSQL | Requires `psycopg[binary,pool]>=3.2` with `autocommit=True, row_factory=dict_row` | **Mandatory** (Phase 6) |
| `langchain-core` | Core LLM/tool interfaces | Messages, `@tool`, runnables, structured outputs | Keep aligned on `1.x` compatible with `langgraph` | **Mandatory** |
| `langchain-litellm` | LiteLLM LangChain adapter | `ChatLiteLLM` / `ChatLiteLLMRouter` on `langchain-core` 1.x | **Use instead of `langchain-community`** to avoid legacy deprecation & Pydantic conflicts | **Mandatory** |
| `litellm` | Multi-provider LLM gateway | Unified interface for Gemini, Groq, Bedrock, OpenAI | Pin carefully alongside `httpx`/`pydantic` | **Mandatory** |
| `boto3` | AWS SDK | Optional Amazon Bedrock auth, CloudWatch, or S3 backups | Only needed if Bedrock/S3/CloudWatch SDK features are enabled | **Optional** |

### D. Document Ingestion & Hybrid Retrieval

| Library | Purpose | Why Needed | Compatibility & Notes | Status |
|---|---|---|---|---|
| `faiss-cpu` | Dense vector similarity | Local, zero-cost vector index | Works on Python 3.12 x64 Windows & Linux Docker | **Mandatory** |
| `rank-bm25` | Sparse lexical search | Lightweight BM25 scoring for exact keywords/IDs | Pure Python, fast, zero external services | **Mandatory** |
| `pypdf` | PDF text extraction | Parses uploaded PDF documents | Lightweight pure-Python PDF parser (Phase 2) | **Mandatory** |
| `numpy` | Vector math / RRF helpers | Required by `faiss-cpu` and `rank-bm25` | Let `faiss-cpu` version constraint govern `numpy` pin | **Mandatory** |
| `sentence-transformers` (or API embeddings) | Embedding / optional reranker | Local embeddings or cross-encoder reranking | **Evaluate in Phase 2:** API embeddings (`litellm` / Gemini `text-embedding-004`) avoid heavy PyTorch CPU image bloat (~2 GB) on EC2! | **Optional** |

### E. Evaluation & Observability

| Library | Purpose | Why Needed | Compatibility & Notes | Status |
|---|---|---|---|---|
| `ragas` | **Chosen** RAG & Agent evaluator | Evaluates faithfulness, relevancy, context precision/recall & agent metrics using LiteLLM judges | Chosen **instead of DeepEval** (single eval framework rule). Compatible with `langchain-core` + `ChatLiteLLM` | **Mandatory** (Phase 9) |
| `langfuse` | LLM tracing & score tracking | Traces multi-step LangGraph runs, latency, tokens, Ragas scores | SDK v5+ uses OpenTelemetry; degrades cleanly when keys unset | **Mandatory** (Phase 9) |
| `structlog` (or stdlib `logging` JSON formatter) | Structured logging | Machine-readable JSON logs for Docker & CloudWatch | Zero-bloat JSON formatting | **Mandatory** |

### F. Backend Testing & Code Quality

| Library | Purpose | Why Needed | Status |
|---|---|---|---|
| `pytest`, `pytest-asyncio` | Test runner | Async FastAPI, graph, and integration tests | **Mandatory (dev)** |
| `httpx` | Async test client | FastAPI `ASGITransport` integration testing | **Mandatory (dev)** |
| `ruff` | Linter + formatter | Fast PEP 8, import sorting, bug checks | **Mandatory (dev)** |
| `mypy` | Static type checking | Enforces Python type hint discipline | **Mandatory (dev)** |

### G. Frontend Stack (React + Vite + TypeScript)

| Package | Purpose | Notes | Status |
|---|---|---|---|
| `react`, `react-dom` | UI library | React 18/19 stable with TypeScript types | **Mandatory** |
| `vite`, `@vitejs/plugin-react` | Build tool & dev server | Fast HMR & optimized production bundle | **Mandatory** |
| `typescript` | Static typing | Strict mode enabled (`"strict": true`) | **Mandatory** |
| `tailwindcss`, `@tailwindcss/vite` | Utility-first styling | Tailwind v4 integrates directly as Vite plugin (no legacy config boilerplate) | **Mandatory** |
| `react-router-dom` | Client-side routing | v7 declarative routes & protected route guards | **Mandatory** |
| `axios` | HTTP API client | Interceptors for JWT attach & 401 refresh rotation | **Mandatory** |
| `lucide-react` | Icons | Lightweight tree-shakeable icons for UI | **Optional** |
| `vitest`, `@testing-library/react`, `@testing-library/jest-dom` | Frontend testing | Component & auth-route tests | **Mandatory (dev)** |
| `eslint`, `prettier` | Frontend lint/format | Code consistency | **Mandatory (dev)** |

> **State Management Note:** Redux/Zustand are **omitted** initially; React Context (`AuthContext`) + custom hooks suffice cleanly until complex client-side state demands otherwise.

---

## 4. Planned Local Development Workflow (Starts in Phase 1)

1. Start Docker Desktop so PostgreSQL and Redis containers can run.
2. Copy `.env.example` to `.env` and add development API keys (Gemini / Groq).
3. Create backend virtual environment (`uv venv` or `python -m venv .venv`) and install pinned Phase 1 dependencies.
4. Start infrastructure (`docker compose up -d postgres redis`) and run `alembic upgrade head`.
5. Run backend (`uvicorn app.main:app --reload`) and frontend (`npm run dev`).
6. Run quality gates before finishing any phase: `ruff check .`, `mypy app`, `pytest`, and `npm run build` / `npm test`.
