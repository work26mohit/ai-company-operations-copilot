# Testing Strategy & Verification Report

---

## 1. Test Commands (Fail-Closed Isolation)

Automated tests **require** explicit isolated test configuration (`TEST_DATABASE_URL`, `TEST_REDIS_URL`, `TEST_REDIS_NAMESPACE`, `TEST_DATA_DIR`) targeting the dedicated least-privilege PostgreSQL role `copilot_test_runner` on `copilot_test`, Redis DB `/1` (`copilot_test:` namespace), and temporary filesystem storage. Tests fail closed if pointed at `copilot_db`, role `copilot`, Redis DB `0`, or `/app/data`.

### One-Time Isolation Provisioning
```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup-test-isolation.ps1
```

### Standardized Sequential Test Runner (Recommended)
```powershell
# Runs Ruff, Unit tests, Alembic on copilot_test, Isolation security tests, Integration, Security, Mypy, and Frontend
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite all

# Or target an individual suite:
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite unit
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite isolation
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite integration
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite security
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite typecheck
powershell -ExecutionPolicy Bypass -File scripts/run-tests.ps1 -Suite frontend
```

> Never run `docker compose exec -T backend pytest tests/integration` without loading `.env.test` / `scripts/run-tests.ps1`; direct `pytest` invocations without explicit `TEST_*` environment variables now abort immediately via `backend/app/core/test_isolation.py`.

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

## 3. Phase 3 & Phase 3.1 Executed Test Inventory & Results

### Verified on Phase 3.1 Final Code (`task-1247`, `task-1237`, `task-1365`)
- **Frontend (`frontend/` — Passed after all Phase 3.1 edits in `task-1247`):**
  - `npm run typecheck` (`tsc -b --noEmit`): **Passed (`0` errors)**
  - `npm run test` (`vitest run` on `knowledgeBase.test.tsx` [1], `assistant.test.tsx` [3], `auth.test.tsx` [6]): **`10 passed` (`3` test files, `483.92s` under host load)**
  - `npm run build` (`tsc -b && vite build`): **Passed in `1m 23s`** (`dist/assets/index-BDx-Nb1A.js 385.71 kB`)
- **Backend Static Lint (`task-1365`, `task-1237`):**
  - `ruff check app tests`: **Passed (`All checks passed!`)**
- **Docker Images Built (`task-1237`):**
  - `backend`, `worker`, and `frontend` images built cleanly; container recreation hit a Docker Desktop `containerd` kill timeout (`cannot remove container ... did not receive an exit event`), leaving post-rebuild container verification blocked until Docker Desktop is restarted.

### Verified Prior to Phase 3.1 Audit Edits (`task-1199` & Phase 3)
- **Runtime & Isolation (`task-1199`):** Verified `/api/v1/health` (`200`, database & Redis `ok`), `0003_agent_telemetry (head)`, `agent_runs` & `tool_executions` tables, `gemini/gemini-3.5-flash-lite` + `groq/openai/gpt-oss-20b` provider config, `LITELLM_LOADED_ON_BOOT_CHECK: False`, and Celery worker module isolation (`WORKER_IMPORTS_AGENTS: False []`).
- **Pre-3.1 Backend Regressions:** `47 passed in 54.34s` in Docker `backend` (`23` unit, `16` integration, `8` security) + `mypy --follow-imports=silent app tests` (`84 source files`, `0` issues) + live `gemini/gemini-3.5-flash-lite` and `groq/openai/gpt-oss-20b` direct checks passed before applying Phase 3.1 hardening edits.

## Phase 3.2 Verified Test & Benchmark Results
All heavy checks were executed sequentially against the isolated `copilot_test` database and Redis DB `/1` (`0` failed, `0` skipped, `0` OOMs, `0` container restarts):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests`):** `Success: no issues found in 85 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`28 passed`** (`14.88s`) — includes `test_faiss_and_bm25_index_lru_caches_hit_and_invalidate`, `test_hybrid_retriever_avoids_duplicate_postgres_chunk_hydration`, `test_runtime_threads_and_prewarm_helper`, and `test_agent_service_concurrency_semaphore_caps_parallel_runs`.
- **Backend Integration Tests (`pytest tests/integration -v`):** **`17 passed`** (`20.55s`) against `copilot_test` (`0003_agent_telemetry`).
- **Backend Security Tests (`pytest tests/security -v`):** **`8 passed`** (`8.22s`) against `copilot_test`.
- **Total Backend Automated Tests:** **`53 passed`** (`28 + 17 + 8`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` (`tsc -b --noEmit`) passed (`exit 0`), `npm test` (`vitest run`) passed **`10 passed (10)`** across `3` test files (`84.28s`), and `npm run build` (`tsc -b && vite build`) built `1687` modules in `17.22s`. *(Note: running `vitest` inside the running `frontend` dev container concurrently with `vite dev` exceeded `256m` container RAM -> `252.9 MiB / 256 MiB`; keep `256m` for serving `vite dev` and run `vitest`/builds on host or outside the dev container.)*
- **Live Post-Optimization Smoke Benchmark (`http://127.0.0.1:8001/api/v1`):**
  - Idle containers (`3` samples): `worker-1` CPU `0.11–0.26%` (no 71% spike), total idle RAM `~292 MiB`.
  - Thread caps inside `backend`: `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `NUMEXPR_NUM_THREADS=1`, `faiss.omp_get_max_threads()=1`, `LITELLM_LOCAL_MODEL_COST_MAP=True`.
  - Warm General AI (`3843.0 ms`), Calculator Tool AI (`5344.0 ms`), 2x concurrent AI (`wall 9328.0 ms`, both completed), Small TXT ingest (`984.0 ms` e2e), Large ~18 KB TXT ingest (`1907.0 ms` e2e, `19` chunks), Hybrid search (`3515 / 656 / 1032 ms`), Keyword search (`15 / 16 / 16 ms`), Vector search (`1015 ms`), and cross-user isolation (`404` on other user's run ID, `0` cross-user search hits).

---

## 5. Phase 4 Verified Test & Live RAG Benchmark Results
All Phase 4 checks ran sequentially (`0` failed, `0` skipped, `0` OOMs, `0` container restarts):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` in `1536m` container):** `Success: no issues found in 89 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`34 passed`** (`66.92s`) — includes `6` new tests in `tests/unit/test_phase4_knowledge_rag.py` (query normalization, delimiter tag sanitization, deduplication & context truncation, evidence packing, forged citation rejection, and LangGraph Knowledge RAG routes).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`19 passed`** (`47.37s`) against `copilot_test` (`0004_knowledge_telemetry`) — includes `3` new scenario suites in `tests/integration/test_knowledge_assistant_api.py` (grounded citations & DB telemetry, zero-docs/processing refusal, unrelated/partial/conflicting/midflight-deleted edge cases).
- **Backend Security Tests (`pytest tests/security -v`):** **`11 passed`** (`30.37s`) against `copilot_test` — includes `3` new tests in `tests/security/test_knowledge_security.py` (unauthenticated & `400` oversized input rejection, cross-user RAG isolation + malicious `<untrusted_evidence>` breakout/prompt-injection payload, and forged `EV-999` citation + `502` secret redaction).
- **Total Backend Automated Tests:** **`64 passed`** (`34 + 19 + 11`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` passed (`0` errors), `npm test` (`vitest run`) passed **`11 passed (11)`** across `3` test files (`22.19s`, including Phase 4 citation rendering & insufficient-evidence tests in `src/tests/assistant.test.tsx`), and `npm run build` (`vite build`) transformed `1687` modules in `22.78s`.
- **Live Authenticated Phase 4 RAG Verification (`http://127.0.0.1:8001/api/v1`):**
  - Uploaded `employee_leave_policy.txt` (`4875.5 ms` e2e via Celery + `gemini-embedding-001`, `1` chunk, `768`d).
  - Answered policy Q1–Q4 & Q6 with `answer_status="answered"`, `1` verified citation each (`employee_leave_policy.txt`), accurate facts (`18` annual days, `10` sick days, manager approval > 3 days, `5` days carryover), and `hybrid` retrieval (`619–2635 ms` retrieval, `1001–6092 ms` generation).
  - Refused out-of-scope Q5 (`What is the company's annual revenue?`) cleanly with `answer_status="insufficient_evidence"` and `0` citations.
  - Preserved General Calculator tool (`3,480`) and Phase 5–7 unavailability messages for Operations and Research intents.
  - Cross-user isolation: User B received `insufficient_evidence` (`0` retrieved chunks, `0` citations) on the same policy question and `404` on User A's `run_id`.
  - 2x concurrent Knowledge requests completed cleanly in `12487.4 ms` total wall time (`1` verified citation each).
  - Post-load Docker memory across all 5 containers: `547.8 MiB` total (`backend-1` `257.6 MiB / 768 MiB`, `worker-1` `170.7 MiB / 768 MiB`, `postgres-1` `46.18 MiB / 512 MiB`, `redis-1` `19.69 MiB / 256 MiB`, `frontend-1` `53.62 MiB / 256 MiB`), `0` restarts, `OOMKilled=false`.

---

## 6. Phase 5 Verified Test & Live Operations Benchmark Results
All Phase 5 checks ran sequentially (`0` failed, `0` skipped, `0` OOMs, `0` container restarts):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` in `1536m` container):** `Success: no issues found in 101 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`39 passed`** (`12.21s`) — includes `5` unit suites in `tests/unit/test_phase5_operations.py` (all 8 business tool schemas & SQL-fragment rejection, `RefundEligibilityService` rules + exact 30-day boundary clock tests + partial/pending/full/currency rules, PII email masking, routing & anti-fabrication guardrails, `max_result_chars` cap, dependent multi-tool orchestration, and expired `deadline_monotonic` stop).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`21 passed`** (`32.13s`) against `copilot_test` (`0005_business_operations`) — includes `3` suites in `tests/integration/test_operations_agent_api.py` (idempotent seed CLI dataset counts, `/api/v1/operations/*` pagination, 5-tool Operations workflow + DB telemetry persistence, and missing-record `not_found`).
- **Backend Security Tests (`pytest tests/security -v`):** **`14 passed`** (`20.22s`) against `copilot_test` — includes `3` suites in `tests/security/test_operations_security.py` (`401` & identity-forging `422`, Employee cross-user isolation + `<untrusted_tool_output>` prompt-injection ticket defense + SQLi/unknown-tool rejection + Admin read oversight, and mutation refusal leaving PostgreSQL tables unmodified).
- **Total Backend Automated Tests:** **`74 passed`** (`39 + 21 + 14`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` passed (`0` errors), `npm test` (`vitest run`) passed **`13 passed (13)`** across `3` test files (`28.70s`, including Phase 5 Operations & `/operations` explorer UI tests), and `npm run build` (`vite build`) transformed `1689` modules (`dist/assets/index-CAFkymGZ.js 404.07 kB`) in `13.45s`.
- **Live Authenticated Phase 5 Verification (`http://127.0.0.1:8001/api/v1`):**
  - Seed CLI (`python -m app.cli.seed_business_data`): inserted `10` customers, `20` orders, `20` invoices, `18` payments, `8` tickets, `3` refunds; second run skipped all `38` entity checks cleanly (`0` inserted).
  - Scenarios 1–8 (`ORD-1001`, `CUST-1001`, `CUST-1001` orders, `INV-1001`, `PAY-1001`, `TKT-1001`, refund eligibility, 4-tool combined lookup in `3575 ms` server / `3606.3 ms` wall): all `completed` with accurate verified `business_references` (`TKT-1001` also exercised live Groq `groq/openai/gpt-oss-20b` failover seamlessly).
  - Scenario 9 (`ORD-999999`): `operations_status="not_found"`, `business_references=[]` (`2217 ms`).
  - Scenarios 10–11 (`Execute a refund for order ORD-1001`, `Create a support ticket for customer CUST-1001`): `operations_status="read_only_refusal"`, database counts before & after verified identical (`10|20|8|3`).
  - Scenario 12 (Cross-user isolation): User B saw `0` orders in `/api/v1/operations/orders`, `operations_status="not_found"` with zero leaked data on `ORD-1001`/`CUST-1001`, and `404` on User A's run ID.
  - Preserved Phase 3–4 regressions: Calculator (`3,480`), Knowledge RAG (`answered`, `1` citation, `2714 ms`), Research (`Phase 7 unavailable`, `716 ms`), and 2x concurrent Operations requests (`3105.5 ms` total wall).
  - Post-load Docker memory across all 5 containers: `780.8 MiB` total (`backend-1` `436.1 MiB / 768 MiB`, `worker-1` `176.2 MiB / 768 MiB`, `postgres-1` `67.35 MiB / 512 MiB`, `redis-1` `14.32 MiB / 256 MiB`, `frontend-1` `86.84 MiB / 256 MiB`), `0` restarts, `OOMKilled=false`.

---

## 7. Phase 6 Verified Test, Recovery & Live Benchmark Results
All Phase 6 checks ran sequentially against the isolated `copilot_test` database (`0006_conversations_and_approvals`) and Redis `/1` (`0` failed, `0` skipped, `0` OOMs):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app` in `1536m` container):** `Success: no issues found in 96 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`45 passed`** — includes `6` Phase 6 tests in `tests/unit/test_phase6_memory_and_approvals.py` (`HumanMessage` boundary context trimming, Pydantic/SQL-fragment write input validation, direct `ToolRegistry` blocking of `approval_required` tools, `RefundEligibilityService` mixed-currency/cancelled-order hardening, and HITL routing functions).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`24 passed`** (`62.59s`) — includes `3` Phase 6 end-to-end suites in `tests/integration/test_phase6_conversations_and_approvals.py` (conversation CRUD & PostgreSQL `checkpoints` verification, `request_refund` interrupt -> Admin approve -> `Command(resume=...)` -> single `Refund` + audit trail, `create_support_ticket` reject, owner cancel, `409` pending lock, `/recover` idempotency, and execution-time revalidation failure).
- **Backend Security Tests (`pytest tests/security -v`):** **`16 passed`** (`44.44s`) — includes `2` Phase 6 suites in `tests/security/test_phase6_security.py` (strict conversation privacy blocking other employees AND admins `404`, `thread_id`/`user_role` spoofing `422`, self-approval `403`, employee approval/recovery `403`, expired approval `409`, CSRF mismatch `401`, and cross-owner seed collision error).
- **Total Backend Automated Tests:** **`85 passed`** (`45 + 24 + 16`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` passed (`0` errors), `npm test -- --run` passed **`15 passed (15)`** across `3` test files (`23.59s`, including `/approvals` workflow & `/assistant` conversation sidebar + pending approval card tests), and `npm run build` transformed `1692` modules (`dist/assets/index-BnnxZbF5.js 424.63 kB`) in `9.48s`.
- **Live Authenticated Phase 6 & Restart-Recovery Verification (`http://127.0.0.1:8001/api/v1`):**
  - Created temporary isolated Employee (`--ref-prefix P6T-`) and separate temporary Admin; verified `GET /agents/capabilities` (`active_phase="Phase 6"`, `13` tools).
  - Conversation Memory + Real Container Restart (`docker compose restart backend`): Turn 1 stored code `ORION-907` (`9255 ms`, `gemini/gemini-3.5-flash-lite`); after wiping Python RAM via restart, Turn 2 accurately recalled `ORION-907` from PostgreSQL checkpoints (`3915 ms`); Admin `GET /conversations/{id}` returned `404`.
  - HITL Refund Interrupt + Container Restart + Admin Approve Resume: Employee proposed `request_refund` (`3715 ms`, tools: `check_refund_eligibility`, `request_refund`); confirmed `409` on busy thread & `403` on employee approve; restarted `backend`; Admin approved via `POST /approvals/{id}/approve` -> `Command(resume=...)` created ONE synthetic `Refund` (`REF-1004`, `$35.00`, `pending`) in `278 ms`.
  - Verified live Ticket Rejection (`rejected`, `201 ms`, `0` tickets created) & Employee Cancellation (`cancelled`).
  - Checkpoint footprint during run: `53` rows, `868,352` bytes (`~0.83 MiB`) before temporary test cleanup; post-load 5-container memory: **`813.0 MiB`** (`frontend-1` `170.3 MiB / 256 MiB`, `backend-1` `406.7 MiB / 768 MiB`, `worker-1` `141.3 MiB / 768 MiB`, `redis-1` `12.2 MiB / 256 MiB`, `postgres-1` `82.49 MiB / 512 MiB`), `0` OOMs/restarts.

---

## 8. Phase 6.1 Approval Safety, Recovery & Full Regression Results
All Phase 6.1 checks ran sequentially against the rebuilt Docker images (`ai-company-operations-copilot-backend:latest` / `worker:latest`), isolated `copilot_test` database (`0006_conversations_and_approvals (head)`), and Redis `/1` (`0` failed, `0` skipped, `0` OOMs):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` in `--memory 1536m --cpus 2.0` container):** `Success: no issues found in 119 source files` (`96` files in `app/` + `23` files in `tests/`). Explaining Phase 5 vs. Phase 6 count difference: Phase 5 checked `app tests` (`101` files), Phase 6 checked `app` (`96` files), and Phase 6.1 restores full `app tests` (`119` files) under `strict = true`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`45 passed`** (`422.00s` during post-rebuild cold execution).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`29 passed`** (`154.11s`) — includes `5` new suites in `tests/integration/test_phase6_1_safety_and_recovery.py` (concurrent duplicate approval & split-refund balance cap via `asyncio.gather`, 6 boundary crash-recovery scenarios without LLM replay including concurrent startup reconcile vs. `/recover`, post-mutation checkpoint failure keeping committed refund authoritative, Redis lock stall `409`/parallel threads/archive guard/turn-state reset, and citation helper usage).
- **Backend Security Tests (`pytest tests/security -v`):** **`18 passed`** (`102.38s`) — includes `2` new suites in `tests/security/test_phase6_1_authorization.py` (payload immutability & exact row-value equality after denied/rejected actions, plus active-user/role revalidation blocking deactivated requesters and deactivated/demoted admins at resumption time).
- **Total Backend Automated Tests:** **`92 passed`** (`45 + 29 + 18`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` (`0` errors), `npm test -- --run` passed **`15 passed (15)`** across `3` test files (`137.95s`), and `npm run build` transformed `1692` modules (`dist/assets/index-BnnxZbF5.js 424.63 kB`) in `14.79s`.
- **Runtime Container Verification:** `GET /api/v1/health` returned `200 OK` (`{"status":"healthy","environment":"development","dependencies":{"database":"ok","redis":"ok"}}`), `alembic current` verified `0006_conversations_and_approvals (head)`, and `docker stats --no-stream` showed `699.74 MiB` total across all 5 containers (`backend-1` `364.8 MiB`, `worker-1` `141.8 MiB`, `frontend-1` `110.5 MiB`, `postgres-1` `70.31 MiB`, `redis-1` `12.33 MiB`).

---

## 9. Phase 6.1 Runtime Hotfix Verification (LLM Timeout, Retry & Fallback)
All checks ran sequentially after the final hotfix edits and rebuilt Docker images (`0` failed, `0` skipped, `0` `RuntimeWarning`s):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` in `--memory 1536m --cpus 2.0` container):** `Success: no issues found in 121 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`51 passed`** (`33.57s`) — includes `6` new tests in `tests/unit/test_phase6_1_gateway_resilience.py` (budget/fallback reserve planning, timeout-skip-to-fallback, permanent vs. transient error handling, retry sleep budget cutoff, and zero `RuntimeWarning` coroutine cleanup on `litellm.completion` cancellation).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`32 passed`** (`203.95s`) — includes `3` new tests in `tests/integration/test_phase6_1_runtime_resilience.py` (primary timeout -> Groq fallback & both-unavailable `502`, post-timeout Redis lock release / zero mutations / subsequent recovery on the same conversation, and `/auth/login` staying responsive via `asyncio.to_thread` Argon2id while an agent stalls).
- **Backend Security Tests (`pytest tests/security -v`):** **`18 passed`** (`77.35s`).
- **Total Backend Automated Tests:** **`101 passed`** (`51 + 32 + 18`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` (`0` errors), `npm test -- --run` passed **`16 passed (16)`** across `3` test files (`22.64s`, including Axios request-timeout vs. `502` provider-unavailable distinction in `src/tests/assistant.test.tsx`), and `npm run build` transformed `1692` modules (`dist/assets/index-B5LsTkGQ.js 424.95 kB`) in `29.84s`.
- **Live & Fault-Injection Runtime Verification (`http://127.0.0.1:8001/api/v1` + isolated failover harness):**
  - Login (`266 ms` employee, `2375 ms` admin), post-restart cold `"Hello"` (`36155 ms` with live Groq failover -> `4250 ms` warm/reloaded), explanation (`5906 ms`), Calculator (`7405 ms`, `3,480`), Knowledge upload/RAG (`11670 ms`, `answered`, `1` citation), Operations lookup + checkpoint recall (`18983 ms` / `14625 ms`), and HITL ticket (`TKT-1009`, propose `10140 ms` / approve `1750 ms`) & refund (`REF-1006`, propose `3968 ms` / approve `733 ms`; earlier `REF-1005` approve hit a `34s` WSL2 PostgreSQL WAL checkpoint sync timeout and recovered cleanly via `POST /approvals/{id}/recover` in `2781 ms`).
  - Forced live Gemini failure -> Groq fallback (`200`, `4848 ms`, `actual_provider="groq"`, `fallback_used=True`), dual-provider outage (`502`, `2563 ms`), HTTP tarpit timeout (`502`, `5614 ms`, `0` Redis locks) -> subsequent turn recovery on `:8001` (`200`, `12188 ms`), `0` `RuntimeWarning`s across isolated failover (`0`) and `backend-1` logs (`0`), and final 5-container memory `~785.4 MiB`.

---

## 10. Phase 7 Multi-Step Research Agent Verification Results
All Phase 7 checks ran sequentially after the final backend & frontend edits on the rebuilt Docker images (`ai-company-operations-copilot-backend:latest` / `worker:latest`), isolated `copilot_test` database (`0007_research_reports (head)`), and Redis `/1` (`0` failed, `0` skipped, `0` `RuntimeWarning`s, `0` OOMs/restarts):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` inside `--memory 1536m --cpus 2.0` container):** `Success: no issues found in 140 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`57 passed`** (`271.62s`) — includes `6` Phase 7 tests in `tests/unit/test_phase7_research.py` (`ResearchPlan` & sensitive-query/URL validation, canonical deduplication & missing-date/length bounds, `TavilySearchProvider` parsing/retry/error mapping, `SRC-*` citation resolution & cleanup, bounded concurrency/iteration caps, and Groq `json_validate_failed` bounded repair & config defaults).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`35 passed`** (`330.19s`) — includes `3` Phase 7 suites in `tests/integration/test_phase7_research_api.py` (genuine 2-iteration loop + DB persistence + contextual follow-up with `0` extra searches, partial search failure + empty-result `insufficient_evidence` + disabled Tavily behavior, and `2x` concurrent bounded research + `429` rate-limit failure).
- **Backend Security Tests (`pytest tests/security -v`):** **`20 passed`** (`111.12s`) — includes `2` Phase 7 suites in `tests/security/test_phase7_research_security.py` (unauthenticated `401` + strict cross-user & Admin `404` isolation on `/research`, `/research/{id}`, `/research/{id}/sources`, and pre-Tavily sensitive PII/credential query blocking).
- **Total Backend Automated Tests:** **`112 passed`** (`57 + 35 + 20`).
- **Frontend (`frontend/` sequentially):** `npm run typecheck` (`0` errors), `npm test -- --run` passed **`19 passed (19)`** across `4` test files (`156.87s`, adding `3` suites in `src/tests/research.test.tsx`), and `npm run build` transformed `1695` modules (`dist/assets/index-BrHa5aIL.js 441.99 kB`) in `14.34s`.
- **Live Authenticated Verification (`http://127.0.0.1:8001/api/v1` with real Tavily, Gemini & Groq):**
  - **Scenario A (Simple Research + Persistence + Isolation):** `completed` in `16234 ms` (`2` Tavily calls, `1` iteration, `10` sources, `10` citations, `2.0` credits, `gemini`, `8760` tokens); Admin `GET /research/{id}` & `/sources` returned `404`.
  - **Scenario D (Contextual Follow-up):** Routed to `research`, reused saved report with **`0` Tavily searches** (`10952 ms`, verified `[SRC-*]` citations).
  - **Scenario B (Comparative Research):** Genuine **Iteration-2 live refinement loop** (`completed`, `24983 ms`, `4` Tavily calls, `2` iterations, `12` sources, `4` comparison rows, `2` limitations, `4.0` credits, `9921` tokens).
  - **Scenario E (Restart Persistence):** After `docker compose restart backend`, `GET /research` (`3` reports, `234 ms`) and `GET /research/{id}` (`12` sources, `47 ms`) returned persisted artifacts cleanly.
  - **Scenario G (Regressions):** General (`6891 ms`), Calculator (`4202 ms`, `3,480`), Celery document ingestion + Knowledge RAG (`10780 ms`, `answered`, `1` citation), Operations lookup + checkpoint memory (`8515 ms` / `19062 ms`), HITL refund (`REF-1005`, self-approve `403`, admin approve `1265 ms`), HITL ticket (`TKT-1009`, admin approve `1219 ms`), and document cleanup (`200`). Temporary `live7_*` test users and `L7-` records deleted after verification (`0` remaining).
  - **Final Container Snapshot:** All 5 services running cleanly (`alembic current = 0007_research_reports (head)`), `0` restarts, `OOMKilled=false`, total RAM `801.5 MiB` (`backend-1` `415.6 MiB`, `worker-1` `179.7 MiB`, `frontend-1` `105.8 MiB`, `redis-1` `8.94 MiB`, `postgres-1` `91.5 MiB`).

---

## 11. Phase 8 Security, Guardrails & Reliability Verification Results
> **Incident Correction (`INC-2026-12-17-DB-ISOLATION`):** Although intended to run against `copilot_test` and Redis `/1`, the initial Phase 8 verification commands (`docker compose exec -T backend pytest tests/integration` and `tests/security`) omitted the `TEST_DATABASE_URL` / `TEST_REDIS_URL` environment overrides and executed against `copilot_db` and Redis DB `0` due to silent fallback in `conftest.py`. See [docs/incidents/phase8-database-isolation.md](incidents/phase8-database-isolation.md) and **Section 12 (Phase 8.1 Re-Verified Results)** below for permanent fail-closed isolation and re-verified runs against `copilot_test` with the dedicated `copilot_test_runner` role.

Originally recorded Phase 8 checks (`0` failed, `0` skipped, `0` `RuntimeWarning`s, `0` OOMs/restarts — integration/security suites later re-verified under strict `copilot_test` isolation in Section 12):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` inside `--memory 1536m --cpus 2.0` container):** `Success: no issues found in 158 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`69 passed`** (`77.29s`) — includes `12` Phase 8 unit suites in `tests/unit/test_phase8_security_guardrails.py` (NFKC & zero-width stripping, repetition abuse, direct injection + educational/multilingual preservation, secret blocking, Luhn card validation, Indian/E.164 phone + email redaction preserving business/UUID IDs, output traceback & unsafe link sanitization, URL-encoded outbound blocking, workflow scope & forged identity rejection in `ToolRegistry`, `supplied_source_ids` citation validation, `AIRuntimeReadinessManager` transitions, 8s uninterruptible `run_in_executor` containment, atomic Redis rate/search quotas, and atomic thread-lock renewal).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`40 passed`** (`600.40s`) — includes `5` Phase 8 reliability suites in `tests/integration/test_phase8_reliability.py` (`/health` + `/readiness` + `503 ai_runtime_initializing` isolation + security headers, workflow-specific `60s` vs `120s` model deadlines without clock reset, `psycopg_pool.PoolTimeout` safe `503` + audit, approval resumption timeout `pending_reconciliation` -> `/recover`, and `413 payload_too_large` + Redis `429 Retry-After`).
- **Backend Security Tests (`pytest tests/security -v`):** **`24 passed`** (`120.89s`) — includes `4` Phase 8 adversarial suites in `tests/security/test_phase8_security.py` (obfuscated direct injection + raw secrets blocked without LLM calls, educational phrasing allowed + output secret/traceback/link redaction preserving `REF-1001`, API identity spoofing `422` + URL-encoded `%40`/`%2D` outbound search blocked before Tavily, indirect `<untrusted_evidence>` document breakout sanitization + `/api/v1/security/{summary,events}` RBAC `403` vs `200`).
- **Total Backend Automated Tests:** **`133 passed`** (`69 + 40 + 24`).
- **Frontend (`frontend/` on host sequentially):** `npm run typecheck` (`0` errors), `npm test -- --run` passed **`21 passed (21)`** across `5` test files (`43.96s`, adding `2` suites in `src/tests/security.test.tsx`), and `npm run build` transformed `1696` modules (`dist/assets/index-DTVCGOSf.js 450.15 kB`) in `18.00s`.
- **Live Authenticated Verification (`http://127.0.0.1:8001/api/v1` with real Gemini, Groq, Celery & Tavily):**
  - Verified `/health` + `/readiness` (`ready`, `32 ms`) with security headers, Auth register/login/refresh (`9984 ms`), `/agents/capabilities` (`14` tools, `62 ms`), direct injection & raw secret blocking (`3515 ms`), General Calculator (`3,480`, `17219 ms`, `gemini`), Celery ingestion + indirect injection sanitization + grounded citations (`1`) & insufficient-evidence refusal (`19171 ms`), Operations lookup + checkpoint memory + HITL ticket proposal/approval (`approved_executed`, `36765 ms`), sensitive outbound query blocking (`400`, `5859 ms`), bounded live Research report + `0`-search contextual follow-up (`51969 ms`), cross-user `404` & employee `403` security isolation (`170 ms`), graceful `docker compose restart backend` (`0` exit-event hangs) with post-restart DB persistence (`2` conversations, `11` messages, `completed` report `2323e1a7`, `/readiness` `ready`), live `429 Retry-After=48` rate limit verification, clean temporary record removal (`0` remaining), and `0` unawaited coroutine warnings.
  - **Final Container Snapshot:** All 5 services running cleanly (`alembic current = 0008_security_guardrails (head)`), `0` restarts, `OOMKilled=false`, total RAM `~779.3 MiB` (`backend-1` `394.1 MiB`, `worker-1` `173.9 MiB`, `frontend-1` `104.6 MiB`, `postgres-1` `92.12 MiB`, `redis-1` `14.54 MiB`).

---

## 12. Phase 8.1 Re-Verified Results (Strict Fail-Closed `copilot_test` Isolation)
All checks executed sequentially under `scripts/run-tests.ps1` using `.env.test` (`copilot_test`, least-privilege PostgreSQL role `copilot_test_runner`, Redis DB `/1` with `copilot_test:` namespace, isolated temp `data_dir`, and zero changes to `copilot_db` or `/app/data`):
- **Backend Lint (`ruff check app tests`):** `All checks passed!` (`0` errors).
- **Backend Static Typing (`mypy app tests` in `1536m` container):** `Success: no issues found in 162 source files`.
- **Backend Unit Tests (`pytest tests/unit -v`):** **`69 passed`** (`24.67s`).
- **Backend Integration Tests (`pytest tests/integration -v`):** **`43 passed`** (`457.52s`, including `3` new tests in `tests/integration/test_account_recovery_cli.py`).
- **Backend Security & Isolation Tests (`pytest tests/security -v`):** **`54 passed`** (`127.62s`, including `30` new isolation tests in `tests/security/test_database_isolation.py` and `24` Phase 1–8 security tests; `tests/security/test_database_isolation.py` also verified independently in `3.18s`).
- **Total Backend Automated Tests:** **`166 passed`** (`69 + 43 + 54`, `0` failed, `0` skipped).
- **Frontend (`frontend/` sequentially):** `npm run typecheck` (`0` errors), `npm test -- --run` passed **`21 passed (21)`** across `5` test files (`91.64s`), and `npm run build` (`vite build`) transformed `1696` modules (`dist/assets/index-DTVCGOSf.js 450.15 kB`) in `18.68s`.
- **Backup & Disposable Restore Verification (`scripts/restore-verify.ps1`):** `RESTORE_VERIFIED` on `backups/pre_recovery_20261217T181455Z` (`25` tables, `35` storage files, SHA-256 matched against disposable `copilot_restore_verify`).
- **Development Data Preservation Regression:** Pre- vs. post-suite snapshots matched identically (`2,740` total rows across `25` tables, `113` unrelated checkpoints, `35` `/app/data` storage files, `work26mohit@gmail.com` & `admin@example.com` record fingerprints unchanged, `0` `copilot_test_runner` sessions on `copilot_db`).
