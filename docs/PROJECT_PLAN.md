# Phase-by-Phase Project Plan (Phases 0–10)

> **Execution Rule:** Work strictly one phase at a time. Do not proceed to the next phase without explicit developer confirmation after the phase completion report.

---

## Phase-Order Evaluation & Recommended Refinements

The proposed 11-phase roadmap (Phase 0–10) is logically sound, with **three important engineering refinements** adopted in this plan:

1. **Baseline Security Cannot Wait Until Phase 8:** Authentication, password hashing, JWT validation, RBAC decorators, user-level DB ownership isolation, file-upload validation, and Pydantic tool schemas are implemented **inline** in Phases 1, 2, and 5. **Phase 8** focuses specifically on *AI/platform security hardening*: prompt-injection detection/isolation, PII redaction, Redis rate limiting, security audit logging, and adversarial security tests.
2. **Baseline Structured Logging Starts in Phase 1:** Request IDs and structured JSON logging are introduced in Phase 1 so every subsequent phase is debuggable; **Phase 9** integrates **Langfuse** tracing/experiment tracking, **Ragas** automated evaluation, and **AWS CloudWatch** log shipping.
3. **Read-Only vs. Mutating Tools Split Across Phases 5 and 6:** Phase 5 builds the controlled tool registry and low-risk read-only tools; **Phase 6** enables persistent LangGraph checkpointing (`AsyncPostgresSaver`) and human-in-the-loop (`interrupt()`) approvals *before* any state-mutating/sensitive tools are permitted.

---

## Phase 0: Repository Audit and Planning *(Current Phase — Completed)*
- **Objective:** Inspect workspace and environment, identify gaps, and produce architecture, database, dependency, environment, deployment, and phase plans without writing application code.
- **Scope:** Local & remote repo inspection, local toolchain audit, technology/dependency pinning plan, architecture & preliminary DB design, `.env.example`, and core planning docs.
- **Dependencies:** None.
- **Deliverables:** `README.md`, `docs/ARCHITECTURE.md`, `docs/PROJECT_PLAN.md`, `docs/DEVELOPMENT.md`, `docs/ENVIRONMENT_VARIABLES.md`, `docs/DECISIONS.md`, `.env.example`.
- **Testing Requirements:** Environment verification commands executed (`python`, `node`, `npm`, `git`, `docker`, `uv`).
- **Acceptance Criteria:** Complete audit report with accurate findings, zero fabricated code claims, and explicit user sign-off before Phase 1.
- **Must NOT Implement Yet:** Any Python/React code, migrations, package installs, Docker builds, or AWS provisioning.

---

## Phase 1: Application Foundation and Authentication *(Completed)*
- **Objective:** Establish the runnable FastAPI + PostgreSQL + Redis + React/Vite/TypeScript skeleton with JWT authentication, RBAC, and core database migrations.
- **Scope:**
  - `.gitignore`, `backend/pyproject.toml` (pinned deps), `docker-compose.yml` (local Postgres + Redis), Alembic setup.
  - Core config (`pydantic-settings`), structured JSON logging, health check (`/health`, `/ready`), global error handlers.
  - `users`, `refresh_tokens`, and initial `audit_logs` tables + Alembic migration.
  - Auth endpoints: register (controlled/admin or initial bootstrap), login, refresh token rotation, logout/revoke, `/me`, RBAC role guard (`admin`, `operator`, `viewer`).
  - Frontend shell: Vite + React + TypeScript + Tailwind v4 + React Router + Axios client with token refresh interceptor, Login page, ProtectedRoute, layout shell.
- **Dependencies:** Phase 0 approval; Docker daemon running locally for Postgres/Redis.
- **Deliverables:** Runnable backend & frontend dev servers, initial Alembic migration, auth/RBAC endpoints, `docs/DATABASE.md`, `docs/API.md` (auth section), `CHANGELOG.md`.
- **Testing Requirements:** `ruff`, `mypy`, `pytest` unit & integration tests (login success, bad credentials, expired/revoked refresh token, RBAC 401/403, migration upgrade/downgrade); frontend TypeScript build (`tsc --noEmit`) & basic render test.
- **Acceptance Criteria:** Users authenticate, refresh tokens rotate safely, protected endpoints enforce RBAC and user isolation, and all tests pass.
- **Must NOT Implement Yet:** Document ingestion, FAISS/BM25, LangGraph, LiteLLM, or Operations/Research agents.

---

## Phase 2: Document Ingestion and Hybrid Retrieval *(Completed — Plus Phase 2.1 Hardening)*
- **Objective:** Build secure document upload, parsing, chunking, metadata persistence, and local hybrid retrieval (FAISS + BM25 + RRF + optional reranker).
- **Scope:**
  - `documents` and `document_chunks_metadata` models + migration.
  - Upload endpoint with MIME/extension/size/SHA-256 validation and user-level isolation (`private` vs `shared`).
  - Background ingestion pipeline: text extraction, chunking, embedding generation (via configurable embedding provider), FAISS index persistence, BM25 index build/update.
  - Hybrid search service: FAISS + BM25 + Reciprocal Rank Fusion + optional reranker, respecting user/role document visibility.
  - Frontend Documents page (upload, status polling, list/delete own docs).
- **Dependencies:** Phase 1 complete.
- **Deliverables:** Ingestion & retrieval modules, search debug endpoint (auth-protected), Documents UI, updated `docs/API.md` & `docs/DATABASE.md`.
- **Testing Requirements:** Unit tests for chunking & RRF math; integration tests for upload validation (oversize/disallowed MIME rejected), user isolation (user A cannot retrieve user B's private doc), and FAISS/BM25 persistence across reload.
- **Acceptance Criteria:** Uploaded documents index cleanly and hybrid retrieval returns ranked, access-controlled chunks.
- **Must NOT Implement Yet:** LangGraph agent workflows, tool calling, or human approvals.

---

## Phase 3: LiteLLM Gateway and Basic LangGraph Workflow *(Completed)*
- **Objective:** Integrate in-process LiteLLM (`langchain-litellm`) with Gemini/Groq capability-aware routing, `langchain-core`, typed `StateGraph` conditional routing, structured intent outputs, safe read-only demonstration tools, execution telemetry (`agent_runs`, `tool_executions`), and the AI Assistant UI (`/assistant`).
- **Scope (Delivered):**
  - `LiteLLMGateway` with single-owner bounded retries, `LITELLM_LOCAL_MODEL_COST_MAP=True`, `gemini/gemini-2.5-flash` primary & `groq/openai/gpt-oss-20b` fallback, and structured output validation + bounded repair (`IntentClassification`).
  - `ToolRegistry` enforcing explicit allowlists, RBAC, Pydantic validation, timeouts, and read-only Phase 3 demo tools (`calculate`, `get_current_datetime`, `get_platform_capabilities`).
  - Stateless LangGraph `StateGraph` (`validate_input -> classify_intent -> generate_response / execute_tools / handle_unavailable_intent / handle_error -> format_final_response`) with step/tool/input/time limits.
  - `agent_runs` and `tool_executions` migration `0003_agent_telemetry` + authenticated `/api/v1/agents/{capabilities,run,runs,runs/{id}}` endpoints + React AI Assistant UI.
- **Deferred Intentionally to Later Phases:** Conversation/message history & `AsyncPostgresSaver` checkpoints (Phase 6), RAG Q&A (Phase 4), business action tools (Phase 5), Langfuse & Ragas (Phase 9).

---

## Phase 4: Knowledge Assistant
- **Objective:** Implement the grounded Knowledge Assistant agent node/subgraph integrated with Phase 2 hybrid retrieval.
- **Scope:**
  - Knowledge Assistant node querying Hybrid Retrieval with user context.
  - Untrusted-data prompt framing (explicitly separating system instructions from retrieved document excerpts).
  - Structured output schema enforcing grounded answers, confidence/abstention when context is missing, and verified source citations (`document_id`, `chunk_id`, `title`, `excerpt`).
  - Frontend citation badges/drawer on assistant messages.
- **Dependencies:** Phases 2 & 3 complete.
- **Deliverables:** Knowledge Assistant LangGraph subgraph, citation persistence in `messages.citations_json`, Frontend citation UI.
- **Testing Requirements:** Tests verifying citation accuracy, graceful "insufficient evidence" fallback when retrieval is empty, and isolation (private documents of other users never leak into answers).
- **Acceptance Criteria:** Knowledge queries return verifiable, citation-backed answers grounded strictly in authorized documents.
- **Must NOT Implement Yet:** Mutating operations tools or Research Agent.

---

## Phase 5: Operations Agent and Controlled Tool Calling
- **Objective:** Build the explicit tool registry, Pydantic-validated read-only/low-risk operational tools, and the Operations Agent workflow.
- **Scope:**
  - `tool_executions` model + migration.
  - Explicit `ToolRegistry` with tool metadata (`risk_level`: `read` vs `write_sensitive`), RBAC role allowlists, and Pydantic argument validation.
  - Initial controlled read-only operational tools (e.g., system/ops status lookup, document inventory query, ticket/task read or dry-run draft preview)—no unrestricted SQL or shell tools.
  - Operations Agent LangGraph node with bounded tool-call loop (`max_iterations`) and `tool_executions` logging.
- **Dependencies:** Phase 3 complete (and Phase 4 recommended for routing clarity).
- **Deliverables:** `tools/` registry & validated tools, Operations Agent subgraph, tool execution audit UI view.
- **Testing Requirements:** Unit tests for invalid tool arguments rejected by Pydantic, unauthorized role tool denials, max-iteration circuit breaker, and `tool_executions` DB logging.
- **Acceptance Criteria:** Operations Agent invokes only registered, authorized tools, logs every invocation, and never exceeds step/retry budgets.
- **Must NOT Implement Yet:** State-mutating external write tools without Phase 6 approval gates.

---

## Phase 6: Persistent Agent State and Human Approvals (HITL)
- **Objective:** Enable PostgreSQL-backed LangGraph checkpointing and human-in-the-loop approval checkpoints for sensitive operational tools.
- **Scope:**
  - `AsyncPostgresSaver` (`langgraph-checkpoint-postgres`) initialized in app lifespan (`checkpointer.setup()`).
  - `approval_requests` and `approval_events` models + migration.
  - Controlled sensitive/mutating tools (e.g., creating/updating an operational ticket, dispatching an approved notification/export) gated by LangGraph `interrupt()`.
  - Approval API (`GET /approvals`, `POST /approvals/{id}/decision`) enforcing role/ownership authorization, idempotency (preventing double-execution), expiration, and `Command(resume=...)`.
  - Frontend Approvals Queue page + inline chat approval status cards.
- **Dependencies:** Phase 5 complete.
- **Deliverables:** Persistent graph checkpointing across restarts, HITL pause/resume workflow, Approvals UI.
- **Testing Requirements:** Integration tests verifying graph pauses before sensitive tool execution, rejects unauthorized approvers (403), prevents duplicate approval submission (409), resumes cleanly on approval, and aborts tool execution cleanly on rejection.
- **Acceptance Criteria:** No sensitive tool executes without a persisted `approved` record; interrupted workflows resume accurately even after backend restart.
- **Must NOT Implement Yet:** Research Agent, Ragas, or AWS deployment.

---

## Phase 7: Research Agent
- **Objective:** Implement a multi-step Research Agent capable of planning sub-questions, gathering internal + controlled tool evidence, verifying findings, and persisting structured reports.
- **Scope:**
  - `research_reports` model + migration.
  - Research Agent LangGraph workflow: Planner -> Parallel/Iterative Gatherer (Hybrid Retrieval + safe read tools) -> Fact/Citation Verifier -> Structured Report Synthesizer.
  - Bounded step/token budgets and concise user-visible progress summaries (no hidden CoT exposure).
  - Research API endpoints + Frontend Research workspace & report viewer/export (Markdown).
- **Dependencies:** Phases 4, 5, and 6 complete.
- **Deliverables:** Research Agent workflow, `research_reports` persistence, Frontend Research UI.
- **Testing Requirements:** Unit & integration tests for multi-step plan bounds, structured report schema validation, source attribution, and user isolation on saved reports.
- **Acceptance Criteria:** Research tasks produce persisted, structured Markdown reports with verifiable citations within configured step limits.
- **Must NOT Implement Yet:** Advanced PII/prompt-injection middleware (Phase 8) or Ragas/Langfuse (Phase 9).

---

## Phase 8: Security Hardening and AI Guardrails
- **Objective:** Harden the platform with AI-specific guardrails, Redis rate limiting, PII protection, and comprehensive security audit trails.
- **Scope:**
  - Prompt-injection heuristic/classifier input guard + untrusted-content boundary enforcement for docs and tool outputs.
  - PII detection & masking/redaction (emails, phone numbers, API keys, SSNs/tokens) before LLM calls and in logs/audit payloads.
  - Redis-backed rate limiting per user/IP on auth, upload, and agent endpoints.
  - Expanded `audit_logs` coverage + security headers middleware + `docs/SECURITY.md`.
- **Dependencies:** Phases 1–7 complete.
- **Deliverables:** `guardrails/` package, rate-limiter dependency, `docs/SECURITY.md`, security test suite.
- **Testing Requirements:** Adversarial tests for prompt injection payloads, PII redaction verification, rate-limit `429` enforcement, cross-tenant IDOR tests across all endpoints, and approval tampering checks.
- **Acceptance Criteria:** All security tests pass, PII is masked in logs/LLM boundaries where configured, and `docs/SECURITY.md` reflects verified controls.
- **Must NOT Implement Yet:** AWS production provisioning (Phase 10).

---

## Phase 9: Evaluation and Observability
- **Objective:** Integrate Ragas automated quality evaluation, Langfuse end-to-end observability, and CloudWatch-ready structured telemetry.
- **Scope:**
  - `evaluation_runs` and `evaluation_results` models + migration.
  - Curated golden evaluation dataset (Knowledge Q&A, Hybrid Retrieval, Operations tool selection).
  - **Ragas** evaluation runner using `ChatLiteLLM` judge (`faithfulness`, `answer_relevancy`, `context_precision`, `context_recall`).
  - **Langfuse** SDK integration (`@observe` / LangChain callback handler, trace ID linkage to `agent_runs`, dataset experiment score upload).
  - CloudWatch-compatible JSON logging format & verification docs.
  - Frontend Evaluation dashboard (view runs, scores, drill-down).
- **Dependencies:** Phases 4–8 complete; optional Langfuse keys (graceful no-op when disabled locally).
- **Deliverables:** `evaluation/` and `observability/` modules, CLI/API eval runner, Frontend Eval UI.
- **Testing Requirements:** Offline mocked tests for Ragas pipeline & score persistence; Langfuse graceful degradation test when disabled/unreachable.
- **Acceptance Criteria:** Evaluation runs execute cleanly, store reproducible metrics in PostgreSQL, and attach trace IDs when Langfuse is enabled.
- **Must NOT Implement Yet:** AWS infrastructure provisioning (Phase 10).

---

## Phase 10: Comprehensive Testing, Docker Hardening, and AWS Deployment
- **Objective:** Finalize production containers, Nginx HTTPS reverse proxy, end-to-end verification, and deploy to AWS EC2 (`https://smartcopilot-ai.duckdns.org`).
- **Scope:**
  - Full-stack `docker-compose.yml` (hardened non-root containers, healthchecks, resource limits, persistent volumes).
  - Nginx config (`deploy/nginx/`) + Certbot HTTPS setup for `smartcopilot-ai.duckdns.org`.
  - EC2 provisioning checklist & cost review with user approval prior to resource creation.
  - CloudWatch log shipping & optional S3 backup script for PostgreSQL dumps + FAISS/BM25 volumes.
  - Final `docs/TESTING.md`, `docs/DEPLOYMENT.md`, `README.md`, and `CHANGELOG.md` audit.
- **Dependencies:** Phases 1–9 complete; explicit user approval of AWS instance specs & estimated monthly costs.
- **Deliverables:** Production Docker images, Nginx TLS config, deployment runbooks, verified live deployment.
- **Testing Requirements:** Full regression suite (`pytest`, Vitest, `docker compose build`, `docker compose up` smoke tests, Alembic fresh-DB migration test, live HTTPS `/health` & auth verification).
- **Acceptance Criteria:** Application runs reliably over HTTPS at `https://smartcopilot-ai.duckdns.org` with zero secrets in Git, verified backups, and complete documentation.
