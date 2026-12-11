# Changelog

All notable changes to **AI Company Operations Copilot** are documented in this file.

## [0.3.0] - 2026-12-10 (Phase 3 – LiteLLM, LangChain & LangGraph Foundation)
### Added
- **In-Process LiteLLM Gateway (`app/llm/gateway.py`):** Wrapped `ChatLiteLLM` (`langchain-litellm`) supporting Gemini primary (`gemini/gemini-3.5-flash-lite`) and Groq fallback (`groq/openai/gpt-oss-20b`), single-layer bounded retries (`litellm.num_retries = 0`), capability verification (`supports_function_calling`, `supports_response_schema`), `litellm.drop_params = True`, `LITELLM_LOCAL_MODEL_COST_MAP=True`, lazy module loading (`_load_litellm()`), and `StructuredOutputValidationError` with bounded 1-attempt schema repair.
- **Controlled Tool Registry (`app/tools/`):** Explicit allowlist `ToolRegistry` enforcing RBAC permissions, Pydantic v2 validation (`extra="forbid"`), timeouts, and read-only demonstration tools (`calculate`, `get_current_datetime`, `get_platform_capabilities`).
- **Typed LangGraph Workflow (`app/agents/`):** `AgentState` (`TypedDict` + `add_messages`), versioned `phase3.v1` prompts, `IntentClassification` structured schema, modular nodes (`CopilotGraphNodes`), conditional edges, and bounded step/tool/input/execution limits.
- **Agent Execution Telemetry (`0003_agent_telemetry`):** Added `agent_runs` and `tool_executions` models, `AgentRunRepository`, and `AgentExecutionService` recording metadata without raw prompts or hidden chain-of-thought.
- **API & Frontend AI Assistant:** Added `/api/v1/agents/{capabilities,run,runs,runs/{run_id}}` routes with ownership enforcement and enabled the `/assistant` AI Assistant UI + Phase 3 Dashboard status cards.
- **Tests:** Added Phase 3 backend unit, integration, and security tests (19 new backend tests; 47 total) plus frontend `assistant.test.tsx` (3 new tests; 10 total).

## [0.2.1] - 2026-12-10 (Phase 2.1 – Live Ingestion Fix, Diagnostic Logging & Concurrency Hardening)
### Fixed
- **Gemini Free Tier `429 RESOURCE_EXHAUSTED` Retry Handling:** Parsed Gemini `RetryInfo.retryDelay` (`24s–60s`), waited on the rate-limited batch while preserving previously embedded batches instead of restarting from chunk 0, and classified permanent (`401`/`403`/`400`/`404`) vs transient (`429`/`5xx`/transport) vs unexpected programming errors.
- **Celery Worker Structured Logging:** Disabled `worker_hijack_root_logger`, connected `after_setup_logger`/`after_setup_task_logger` to emit unbuffered `JsonLogFormatter` logs on `stderr`, propagated `celery_task_id_ctx`, and scrubbed Google `AIza...` API keys in `sanitize_log_text`.
- **Ingestion Concurrency & Reliability:** Added atomic conditional SQL `UPDATE ... WHERE ... RETURNING` document claiming, stale `processing` timeout recovery (`STALE_PROCESSING_TIMEOUT_MINUTES`), unified per-user `user_index` distributed write lock across ingestion/deletion/reindexing, and FAISS/BM25 compensation on DB rollback.
- Verified live end-to-end Gemini ingestion (`210`-chunk PDF + HTTP upload/search/delete smoke test) and expanded backend suite to 28 passing tests.

## [0.2.0] - 2026-12-10 (Phase 2 – Document Ingestion, Embeddings, FAISS, BM25 & Hybrid Retrieval)
### Added
- Database models `Document` (`documents`) and `DocumentChunk` (`document_chunks`, `document_chunks_faiss_id_seq`) with Alembic migration `0002_documents_and_chunks`.
- Secure file validation service (`PDF`, `DOCX`, `CSV`, `TXT`) with extension, MIME, magic-byte/ZIP-structure, ZIP-bomb, NUL-byte, empty-file, size-limit, path-traversal, and SHA-256 checks.
- Private UUID-keyed `LocalStorageService` abstraction (`StorageBackend`) under `DATA_DIR/uploads`.
- Structured `DocumentParser` (page-preserving PDF, heading/table-preserving DOCX, column-preserving CSV, multi-encoding TXT) and sentence-aware `ChunkingService`.
- `EmbeddingProvider` protocol with verified `GeminiEmbeddingProvider` (`google-genai`, `gemini-embedding-001`, Matryoshka `output_dimensionality`, `RETRIEVAL_DOCUMENT`/`RETRIEVAL_QUERY`, batching <= 100, retry/backoff, L2 normalization).
- Per-user isolated `FaissIndexStore` (`IndexIDMap2(IndexFlatIP)` + `metadata.json`), JSON-only `Bm25IndexStore`, Redis/local `user_write_lock`, and `HybridRetrieverService` with Reciprocal Rank Fusion (RRF).
- Durable Celery + Redis `worker` service (`ingest_document_task`, `reindex_user_documents_task`) sharing `copilot_data` volume with `backend`.
- Versioned `/api/v1/documents/*` and `/api/v1/retrieval/search` endpoints enforcing strict user ownership.
- Frontend Knowledge Base page (`/knowledge`) with upload validation, status polling, reprocess/reindex/delete, and Hybrid Retrieval Explorer.
- Added backend Phase 2 unit/integration/security tests (24 total passing) and frontend Knowledge Base tests (7 total passing).

## [0.1.0] - 2026-12-10 (Phase 1 – Application Foundation, Authentication & Dashboard)
### Added
- Backend FastAPI modular structure (`app/api/v1/routes/`, `core/`, `db/`, `models/`, `schemas/`, `repositories/`, `services/`, `dependencies/`, `cli/`).
- Pinned backend dependencies (`backend/requirements.txt`, `backend/requirements-dev.txt`) and `pyproject.toml` (`ruff`, `mypy`, `pytest`).
- SQLAlchemy 2.x + `psycopg` v3 async engine, Redis async manager, and Alembic migration `0001_initial_auth` (`users`, `refresh_tokens`).
- Argon2id password hashing (`pwdlib`), PyJWT short-lived access tokens, `HttpOnly` refresh token rotation with reuse detection, double-submit CSRF + Origin validation, and RBAC (`admin`, `employee`).
- Secure one-time admin bootstrap CLI (`python -m app.cli.create_admin`).
- Structured JSON logging with correlation ID middleware (`X-Request-ID`) and secret redaction.
- Health endpoint (`GET /api/v1/health`) verifying PostgreSQL and Redis connectivity.
- React + Vite + TypeScript + Tailwind CSS v4 frontend with in-memory token management, single-flight refresh restoration, Login, Register, Dashboard, Profile, and NotFound pages, plus disabled future-phase navigation placeholders.
- Docker Compose development environment (`postgres`, `redis`, `backend`, `frontend`) with internal-only DB/Redis networking and `.dockerignore` files.
- Backend unit/integration/security test suite (15 tests) and frontend Vitest suite (6 tests).
- Added `docs/DATABASE.md`, `docs/API.md`, `docs/SECURITY.md`, `docs/TESTING.md`, and updated `README.md`, `docs/DEVELOPMENT.md`, `docs/ENVIRONMENT_VARIABLES.md`.

## [0.0.1] - 2026-12-10 (Phase 0 – Project Planning & Repository Audit)
### Added
- Repository and development environment audit.
- Initial planning documentation (`README.md`, `docs/ARCHITECTURE.md`, `docs/PROJECT_PLAN.md`, `docs/DEVELOPMENT.md`, `docs/ENVIRONMENT_VARIABLES.md`, `docs/DECISIONS.md`, `.env.example`).
