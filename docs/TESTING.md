# Testing Strategy & Verification Report

---

## 1. Test Commands

### Backend (Inside Running Docker Compose `backend` Container — Recommended)
Runs `ruff`, `mypy`, Alembic migrations against isolated `copilot_test` DB, and all unit + integration + security `pytest` tests against real PostgreSQL 16 and Redis 7:

```powershell
docker compose exec -T backend python -c "import os, subprocess, sys; env = os.environ.copy(); test_url = env['DATABASE_URL'].replace('/copilot_db', '/copilot_test'); env['DATABASE_URL'] = test_url; env['TEST_DATABASE_URL'] = test_url; env['TEST_REDIS_URL'] = 'redis://redis:6379/1'; r1 = subprocess.run(['ruff', 'check', 'app', 'tests']); r2 = subprocess.run(['mypy', 'app', 'tests']); r3 = subprocess.run(['pytest', '-v'], env=env); sys.exit(r1.returncode or r2.returncode or r3.returncode)"
```

### Backend Unit Tests (Local Python `.venv`, No DB/Redis Required)
```powershell
cd backend
.venv\Scripts\ruff.exe check app tests
.venv\Scripts\mypy.exe app tests
.venv\Scripts\pytest.exe tests/unit -v
```

### Frontend (`Vitest` + `React Testing Library` + TypeScript)
```powershell
cd frontend
npm run typecheck
npm run test
npm run build
```

---

## 2. Phase 2 Executed Test Inventory & Results

### Backend (`pytest -v` in Docker `backend` container: **28 passed, 0 failed**)
- **Unit Tests (`tests/unit/` — 15 passed):**
  - `test_security_and_config.py` (6 passed): Argon2id hashing, PyJWT roundtrip/tampering, refresh SHA-256 hashing, CSRF comparison, production settings invariants, JSON log redaction.
  - `test_phase2_ingestion_and_retrieval.py` (9 passed): Filename sanitization & storage path-traversal rejection; file upload validation (extension, MIME, PDF `%PDF-` signature, DOCX ZIP structure, NUL bytes, empty & >1 MB oversized files); PDF/DOCX/CSV/TXT parsing & sentence-aware chunking; `GeminiEmbeddingProvider` batching, `429` `RetryInfo.retryDelay` parsing & preservation of completed batches, permanent error (`403`)/programming error (`TypeError`) non-retry verification, key scrubbing (`sanitize_log_text`), dimension check & L2 normalization; per-user `FaissIndexStore` persistence, vector removal, & `IndexCompatibilityError` on dimension/model mismatch; `Bm25IndexStore` tokenization/ranking & RRF fusion math.
- **Integration Tests (`tests/integration/` — 10 passed):**
  - `test_auth_and_users.py` (5 passed): Registration, role escalation prevention (`422`), duplicate/invalid email, wrong password/inactive user, login + `/users/me` + refresh rotation + reuse detection + logout, Admin vs Employee RBAC.
  - `test_db_and_health.py` (2 passed): PostgreSQL unique/FK constraints & cascade delete, `/api/v1/health` PostgreSQL/Redis check.
  - `test_documents_and_retrieval.py` (3 passed): Upload (`202`), duplicate SHA-256 rejection (`409`), deterministic ingestion pipeline, status inspection, `hybrid`/`vector`/`keyword` retrieval, reprocessing (`202`), deletion cleanup (DB, chunks, FAISS, BM25, file), mid-processing deletion race safety, atomic concurrent document claim, stale `processing` recovery, and FAISS rollback compensation on BM25/DB failure.
- **Security Tests (`tests/security/` — 3 passed):**
  - `test_auth_security.py` (2 passed): CSRF & Origin protection, `503` when Redis unavailable.
  - `test_retrieval_isolation.py` (1 passed): Unauthenticated rejection (`401`), cross-user isolation blocking User B from listing, viewing, reprocessing, deleting, or searching User A's confidential documents across `hybrid`, `vector`, and `keyword` modes (even with `document_ids` filter spoofing).

### Live Gemini API & Celery Worker Verification (Phase 2.1)
- Reprocessed 210-chunk PDF (`BASWE_-_100_AI_Engineering_Interview_Questions.pdf`) via Celery prefork worker against real `gemini-embedding-001` (`768`d): handled Free Tier `429 RESOURCE_EXHAUSTED` (`100` embed requests/min) cleanly using `RetryInfo.retryDelay`, preserved completed batches, logged structured JSON diagnostics, and completed with `210` DB chunks, `210` FAISS vectors, and `210` BM25 documents.
- End-to-end HTTP smoke test (`/documents/upload` -> Celery + Gemini -> `/retrieval/search` in `vector`/`keyword`/`hybrid` -> cross-user `404`/empty isolation -> `/documents/{id}` delete) passed.

### Static Analysis & Migrations
- `ruff check app tests`: **Passed (0 errors)**
- `mypy app tests`: **Passed (`Success: no issues found in 64 source files`)**
- `alembic upgrade head` & `alembic current`: **Applied `0002_documents_and_chunks (head)` cleanly on both `copilot_db` and `copilot_test`**

### Frontend (`npm run typecheck`, `npm run test`, `npm run build` — **7 passed, 0 failed**)
- `tsc -b --noEmit`: **Passed (0 errors)**
- `vitest run` (`src/tests/auth.test.tsx` [6] + `src/tests/knowledgeBase.test.tsx` [1]): **7 passed**
- `vite build`: **Passed** (`dist/assets/index-Cq5ve8Yg.js` built cleanly)

---

## 3. Phase 3 Executed Test Inventory & Results

### Backend (`pytest` — **47 total tests across Phases 1–3; 19 new Phase 3 tests**)
- **Local Unit Tests After Final Edit (`tests/unit/` — `23 passed in 241.87s` under host memory load):**
  - `test_phase3_gateway_tools_graph.py` (8 passed): Missing API key handling (`ExternalServicePermanentError`), bounded transient `429` retry limit, non-retryable permanent `401` guard, eligible timeout fallback + incompatible-capability fallback refusal, `IntentClassification` structured validation + bounded 1-step repair & invalid schema rejection, LangGraph conditional routing helpers, `ToolRegistry` schema/RBAC/unknown/timeout/domain checks, and `max_tool_calls` loop cap + isolated node validation.
  - `test_phase2_ingestion_and_retrieval.py` (9 passed) & `test_security_and_config.py` (6 passed): Phase 1–2 regression coverage.
- **Full Container Suite (`pytest -v` against PostgreSQL 16 + Redis 7):**
  - Ran `47 passed in 54.34s` (unit + integration + security, including `test_agents_api.py` [6 tests] & `test_agent_security.py` [5 tests]) on the built Phase 3 image prior to adding the lazy `_load_litellm()` wrapper in `gateway.py` and `follow_imports = "skip"` in `pyproject.toml`. Re-running full container integration/security tests after the lazy-loader wrapper is pending Docker WSL2 memory relief (`0.34–0.61 GB` host free RAM across 9 concurrent containers).

### Live Provider Verification (`gemini-embedding-001`, `gemini-3.5-flash-lite`, `groq/openai/gpt-oss-20b`)
- Verified `groq/openai/gpt-oss-20b` live chat completion, `IntentClassification` structured output (no repair), and LangGraph `calculate` tool execution (`3480.0`).
- Verified `gemini/gemini-3.5-flash-lite` live chat completion, `IntentClassification` structured output (no repair), transient retry recovery, and LangGraph `calculate` tool execution (`3480`) with `litellm.drop_params = True`.
- Discovered that `gemini-2.5-flash` returns HTTP `404 NOT_FOUND` on `generateContent` for the configured Gemini key and `groq/llama-3.3-70b-versatile` is inactive / lacks tool & JSON schema metadata support (`supports_function_calling=False`, `supports_response_schema=False`) in `litellm==1.113.1`.
- **Not Yet Live-Verified Over Container HTTP:** Full FastAPI `uvicorn` `/api/v1/agents/run` HTTP cycle and browser `/assistant` submission remain pending `.env` model update (`LITELLM_PRIMARY_MODEL=gemini/gemini-3.5-flash-lite`, `LITELLM_FALLBACK_MODEL=groq/openai/gpt-oss-20b`) and Docker WSL2 memory relief.

### Static Analysis & Migrations
- `ruff check app tests`: **Passed (0 errors)** after final edit.
- `mypy --follow-imports=silent app tests`: **Passed (`Success: no issues found in 84 source files`)** on the Phase 3 codebase prior to converting `litellm` imports in `gateway.py` to lazy `_load_litellm()`.
- `alembic upgrade head` & `alembic current`: **Applied `0003_agent_telemetry (head)` cleanly on both `copilot_db` and `copilot_test`**.

### Frontend (`npm run typecheck`, `npm run test`, `npm run build` — **10 passed, 0 failed**)
- `tsc -b --noEmit`: **Passed (0 errors)** after all frontend edits.
- `vitest run` (`auth.test.tsx` [6] + `knowledgeBase.test.tsx` [1] + `assistant.test.tsx` [3]): **10 passed**.
- `vite build`: **Passed** (`dist/assets/index-DP4z0VyY.js` built cleanly).
