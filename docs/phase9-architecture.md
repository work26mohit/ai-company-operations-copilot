# Phase 9 Architecture & Repository Audit: Evaluation, Observability & AI Quality Monitoring

- **Phase:** 9.0 (Audit & Architecture Plan — No Implementation Changes Applied Yet)
- **Status:** Drafted for User Approval
- **Scope:** Observability & tracing hierarchy, optional Langfuse integration, `LiteLLMGateway` instrumentation, deterministic + optional Ragas evaluation framework, versioned synthetic datasets, PostgreSQL persistence, Admin analytics APIs, React Evaluation & Analytics dashboard, and targeted deferred-issue remediation (excluding Phase 10 / AWS).

---

## 1. Current-State Repository Inventory

### 1.1 Existing Database Schema & Migrations (`backend/alembic/versions/0001`–`0008`)
No evaluation tables or `llm_usage_events` table exist yet (`docs/DATABASE.md` §4 marks `evaluation_runs` and `evaluation_results` as planned for Phase 9). Existing telemetry and audit tables available for reuse and correlation:

| Table | Purpose | Existing Identifiers / Telemetry Columns | Location |
|---|---|---|---|
| `agent_runs` | Per-turn LangGraph run telemetry | `id` (`run_id`), `owner_user_id`, `request_id`, `conversation_id`, `approval_request_id`, `research_report_id`, `workflow_name`, `detected_intent`, `execution_status`, `requested_model`, `actual_provider`, `actual_model`, `fallback_used`, `input_tokens`, `output_tokens`, `total_tokens`, `duration_ms`, `safe_error_category`, RAG fields (`retrieval_mode`, `retrieval_duration_ms`, `retrieved_candidate_count`, `selected_evidence_count`, `citation_count`, `answer_status`, `generation_duration_ms`), Ops fields (`operations_status`, `business_reference_count`, `approval_wait_ms`), Research fields (`research_status`, `search_attempt_count`, `successful_search_count`, `failed_search_count`, `research_iteration_count`, `research_source_count`, `research_citation_count`, `estimated_search_credits`, `search_duration_ms`), Security fields (`guardrail_action`, `guardrail_reason_code`, `output_redacted_count`), `created_at`, `completed_at` | [agent_run.py](file:///f:/ai-company-operations-copilot/backend/app/models/agent_run.py) |
| `tool_executions` | Per-tool execution audit linked to `agent_runs` | `id` (`tool_execution_id`), `agent_run_id`, `tool_name`, `execution_status` (`completed`/`denied`/`failed`/`timed_out`), `duration_ms`, `safe_error_category`, `created_at` | [tool_execution.py](file:///f:/ai-company-operations-copilot/backend/app/models/tool_execution.py) |
| `security_events` | Non-sensitive security, guardrail & rate-limit audit log | `id`, `event_id` (`sec-<uuid>`), `request_id`, `agent_run_id`, `user_id`, `event_category`, `severity`, `policy_id`, `reason_code`, `action_outcome`, `route_path`, `duration_ms`, `created_at` | [security_event.py](file:///f:/ai-company-operations-copilot/backend/app/models/security_event.py) |
| `approval_requests` & `approval_audit_logs` | HITL approval state machine & immutable transitions | `id` (`approval_request_id`), `owner_user_id`, `conversation_id`, `agent_run_id`, `thread_id`, `action_type`, `status`, `decided_by_user_id`, `created_at`, `decided_at`, `executed_at` | [approval.py](file:///f:/ai-company-operations-copilot/backend/app/models/approval.py) |
| `conversations` & `conversation_messages` | User-visible chat history decoupled from checkpoints | `conversation_id`, `thread_id`, `sequence_number`, `agent_run_id`, `display_metadata` | [conversation.py](file:///f:/ai-company-operations-copilot/backend/app/models/conversation.py) |
| `research_reports` & `research_sources` | Structured external research outputs & `SRC-*` URLs | `id`, `agent_run_id`, `conversation_id`, `status`, `search_attempt_count`, `estimated_credits`, `duration_ms` | [research.py](file:///f:/ai-company-operations-copilot/backend/app/models/research.py) |
| `documents` & `document_chunks` | Private uploaded files, chunk texts, `faiss_vector_id` | `id`, `owner_user_id`, `processing_status`, `chunk_count`, `embedding_model`, `embedding_dimension` | [document.py](file:///f:/ai-company-operations-copilot/backend/app/models/document.py) |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | Managed by `langgraph-checkpoint-postgres==3.3.0` | `thread_id`, `checkpoint_ns`, `checkpoint_id` | [checkpointer.py](file:///f:/ai-company-operations-copilot/backend/app/db/checkpointer.py) |

### 1.2 Existing Telemetry, Logging, Gateway & Agent Pipeline
- **Structured JSON Logging & ContextVars ([logging.py](file:///f:/ai-company-operations-copilot/backend/app/core/logging.py))**:
  - `correlation_id_ctx` propagates `request_id` (`X-Request-ID` in `main.py`), and `celery_task_id_ctx` propagates `task_id`.
  - **Gap / Deferred Bug #2 Confirmed**: `_SENSITIVE_KEY_PATTERN = re.compile(r"(password|secret|token|authorization|cookie|jwt|api_key)", re.IGNORECASE)` matches the substring `token` inside `total_tokens`, `input_tokens`, and `output_tokens`, turning numeric token counts into `"[REDACTED]"` in logs.
- **LiteLLM Gateway ([gateway.py](file:///f:/ai-company-operations-copilot/backend/app/llm/gateway.py))**:
  - Centralizes `ainvoke_chat()` and `ainvoke_structured()` with bounded `asyncio.wait`, `_CANCEL_GUARD_CTX`, `_attach_abandoned_task_drain` (Phase 8.2), retry classification, and automatic Gemini -> Groq fallback.
  - **Gaps**:
    1. Token usage (`TokenUsage`) and `duration_ms` are aggregated only at the node output level and overwritten/merged into `AgentState.token_usage`; per-attempt / per-provider / fallback / retry / timeout / rate-limit / estimated-cost events are only emitted as ad-hoc log warnings, **not** persisted per invocation (`llm_usage_events`) or linked to `span_id`.
    2. `provider_reported` vs `estimated` token status and `estimated_cost_usd` are not recorded.
    3. Nested calls (e.g. `classify_intent` + `operations_agent` + `validate_citations` repair + `plan_research` + `generate_research_report`) need clean parent/child span accounting so agent-level totals never double-count retries or failed primary calls when falling back.
    4. Underlying synchronous `run_in_executor` threads inside `litellm` cannot be killed if a provider socket hangs without respecting timeout; abandoned thread occurrences should be tracked explicitly in telemetry (Deferred Issue #3).
- **LangGraph Workflow & Checkpoints ([state.py](file:///f:/ai-company-operations-copilot/backend/app/agents/state.py), [nodes.py](file:///f:/ai-company-operations-copilot/backend/app/agents/nodes.py), [agent_service.py](file:///f:/ai-company-operations-copilot/backend/app/services/agent_service.py), [checkpointer.py](file:///f:/ai-company-operations-copilot/backend/app/db/checkpointer.py))**:
  - `AgentState` tracks `request_id`, `run_id`, `user_id`, `conversation_id`, `thread_id`, `current_step`, `tool_summaries`, `token_usage`, `workflow_started_monotonic`.
  - **Deferred Bug #1 Confirmed**: In `nodes.py` (`generate_research_report` and `validate_research_citations`), `"research_report": report.model_dump()` stores the `ResearchReportStatus` `StrEnum` object inside checkpointed state rather than `report.model_dump(mode="json")`, triggering LangGraph's `JsonPlusSerializer` unregistered-type deserialization warning.
  - **Deferred Issue #4 Confirmed**: `checkpoints`, `checkpoint_blobs`, and `checkpoint_writes` have no retention/pruning command yet (`docs/DATABASE.md` §2).
- **Retrieval & Citations ([hybrid_retriever.py](file:///f:/ai-company-operations-copilot/backend/app/retrieval/hybrid_retriever.py), [knowledge.py](file:///f:/ai-company-operations-copilot/backend/app/agents/knowledge.py), [schemas.py](file:///f:/ai-company-operations-copilot/backend/app/agents/schemas.py))**:
  - `HybridRetrieverService.search()` returns `RetrievalResultItem` with stable `chunk_id`, `document_id`, `filename`, `score`, `retrieval_source` (`vector`/`keyword`/`hybrid`), `chunk_index`, `page_number`.
  - `validate_and_resolve_citations()` resolves `[EV-N]` against live DB `verify_available_chunks_for_owner()`, emitting `CitationReference`.
- **Tavily Quotas ([rate_limiter.py](file:///f:/ai-company-operations-copilot/backend/app/security/rate_limiter.py))**:
  - **Deferred Issue #5 Confirmed**: `consume_research_search_quota` enforces hourly per-user (`40`) and daily global (`250`) Redis counters (`3700s` / `86500s` TTL), with no monthly credit cap yet.
- **Security Audit API ([security.py](file:///f:/ai-company-operations-copilot/backend/app/api/v1/routes/security.py))**:
  - Existing Admin-only `GET /api/v1/security/summary` and `GET /api/v1/security/events` (`require_admin` dependency).

### 1.3 Existing Frontend Routes & Components
- [DashboardLayout.tsx](file:///f:/ai-company-operations-copilot/frontend/src/layouts/DashboardLayout.tsx#L39) already contains the disabled placeholder nav item:
  `{ label: 'Evaluation', icon: FlaskConical, disabled: true, plannedPhase: 'Phase 9' }`.
- [App.tsx](file:///f:/ai-company-operations-copilot/frontend/src/app/App.tsx) registers `/dashboard`, `/assistant`, `/conversations`, `/approvals`, `/knowledge`, `/operations`, `/research`, `/profile`.
- [DashboardPage.tsx](file:///f:/ai-company-operations-copilot/frontend/src/pages/dashboard/DashboardPage.tsx) already demonstrates the repo's Admin-only card gating (`user?.role === 'admin'`) and non-chart Tailwind summary cards/tables.
- No heavy charting library (`recharts`, `chart.js`, `d3`) is installed in `frontend/package.json` (only React 19, Tailwind v4, Axios, Lucide).

### 1.4 Existing Dependencies, Runtime Constraints & Test Isolation
- **Python Environment ([requirements.txt](file:///f:/ai-company-operations-copilot/backend/requirements.txt))**: Python 3.12, FastAPI `0.166.0`, Pydantic `2.14.4`, SQLAlchemy `2.1.10`, `psycopg[binary,pool]==3.3.10`, `litellm==1.113.1`, `langchain-core==1.9.3`, `langgraph==1.3.1`, `langchain-litellm==0.12.0`. Neither `langfuse` nor `ragas` is currently installed.
- **Infrastructure Constraints ([docker-compose.yml](file:///f:/ai-company-operations-copilot/docker-compose.yml))**:
  - Host has `7.88 GiB` physical RAM; WSL2/Docker Desktop VM has `3.76 GiB` RAM and 4 vCPUs.
  - 5-container compose budget: `postgres` (`512m`), `redis` (`256m`, `maxmemory 192mb`), `backend` (`1024m`), `worker` (`512m`, `concurrency=1`), `frontend` (`256m`) = `2.5 GiB` total caps (`~539 MiB` idle RSS).
  - Running a 6th `1536m` container for full-repo `mypy app tests` caused WSL2 swap contention (Deferred Issue #6).
- **Test Isolation ([test_isolation.py](file:///f:/ai-company-operations-copilot/backend/app/core/test_isolation.py), [conftest.py](file:///f:/ai-company-operations-copilot/backend/tests/conftest.py), [run-tests.ps1](file:///f:/ai-company-operations-copilot/scripts/run-tests.ps1))**:
  - Fail-closed isolation enforces `copilot_test` via `copilot_test_runner`, Redis DB `/1` (`copilot_test:` prefix), temporary `TEST_DATA_DIR`, and `default_enqueue_ingestion` stubbing.

---

## 2. Proposed Component Architecture

Following **ADR-001** (modular monolith) and **ADR-002** (Ragas over DeepEval), Phase 9 adds two clean internal packages under `backend/app/`, minimal instrumentation hooks in existing services, an optional evaluation CLI/runner package, one additive migration (`0009_evaluation_and_observability`), Admin API routes, and an Admin-gated Frontend `/evaluations` workspace.

```
backend/app/
├── observability/
│   ├── __init__.py
│   ├── context.py          # ContextVar trace_id / span_id / parent_span_id / agent_run_id propagation
│   ├── schemas.py          # TraceEvent, SpanRecord, LLMUsageRecord, CostEstimate
│   ├── pricing.py          # Versioned model cost table (Gemini, Groq, OpenAI) + null when unknown
│   ├── redaction.py        # Safe metadata-only payload scrubber for traces & external export
│   ├── langfuse_adapter.py # Optional lazy Langfuse v3/v5 OpenTelemetry adapter (circuit/timeout guarded)
│   └── tracer.py           # Unified Tracer emitting structured JSON + DB llm_usage_events + optional Langfuse
├── evaluation/
│   ├── __init__.py
│   ├── schemas.py          # DatasetCase, MetricResult, EvalRunConfig, EvalSummary, ComparisonReport
│   ├── dataset_loader.py   # Versioned JSON/YAML dataset loader & integrity validator
│   ├── metrics/
│   │   ├── retrieval.py    # Deterministic Recall@K, Precision@K, MRR, HitRate@K, CitationValidity, Isolation
│   │   ├── answer.py       # Deterministic + clearly labeled Heuristic grounding/sufficiency/unsupported-claim
│   │   ├── agent.py        # Intent, routing, tool selection/args, approval enforcement, research, security
│   │   └── ragas_judge.py  # Optional, cost-bounded Tier-3 Ragas adapter using ChatLiteLLM (opt-in only)
│   ├── runner.py           # Bounded async/deterministic evaluation orchestrator (mocked default; guarded live opt-in)
│   └── reporters.py        # JSON + Markdown report generator & baseline diff comparator
├── api/v1/routes/evaluations.py
├── models/evaluation.py    # EvaluationDataset, EvaluationCase, EvaluationRun, EvaluationResult, LLMUsageEvent
├── repositories/evaluation_repository.py
├── services/evaluation_service.py
└── schemas/evaluation.py

evaluation/                 # Top-level versioned benchmark suites & CLI entrypoints
├── datasets/
│   ├── knowledge/v1_knowledge_cases.json
│   ├── operations/v1_operations_cases.json
│   ├── research/v1_research_cases.json
│   └── security/v1_security_cases.json
├── reports/                # Gitignored or sample generated reports
└── run_eval.py             # CLI wrapper invoking app.evaluation.runner
```

---

## 3. Data Flow & Trace Hierarchy

Every agent invocation (`POST /api/v1/agents/run` and `POST /api/v1/approvals/{id}/{approve|reject|cancel|recover}`) establishes an explicit trace tree reusing existing correlation IDs:

```
User Request (request_id = X-Request-ID, user_id)
  └── Agent Run (agent_run_id = AgentRun.id, trace_id = uuid4/OTel-hex, conversation_id, thread_id)
        └── LangGraph Workflow (span: copilot_foundation)
              ├── Workflow Node (span: validate_input | classify_intent | retrieve_knowledge_evidence | operations_agent | plan_research | ...)
              │     ├── Retrieval Operation (span: hybrid_retrieval, metadata: mode, top_k, candidates, duration_ms)
              │     ├── LLM Invocation (span: llm_call -> LLMUsageEvent per actual provider attempt, parent_span_id = node_span_id)
              │     ├── Tool Execution (span: tool:<name>, tool_execution_id = ToolExecution.id, status, duration_ms)
              │     └── Approval Event (span: approval:<action_type>, approval_request_id, outcome)
              └── Final Response (sanitized output_redacted_count, total non-double-counted usage, terminal status)
```

### Non-Double-Counting Rules
1. **Per-Attempt `llm_usage_events`**: `LiteLLMGateway` records **one `LLMUsageRecord` per physical provider call** (including retries and fallback attempts) with `attempt_number`, `is_fallback`, `outcome` (`succeeded` / `timeout` / `rate_limited` / `provider_error` / `cancelled` / `abandoned`), `latency_ms` via `time.monotonic()`, provider-reported tokens (`usage_source = "provider_reported" | "unavailable"`), and `estimated_cost_usd` (`None` if pricing or tokens are unknown — never `0.0`).
2. **Agent Run Rollup (`agent_runs`)**: Aggregates tokens **only across invocations belonging to that `agent_run_id`** without counting failed/timed-out attempts twice, and records `actual_provider`/`actual_model` from the final successful model (or `None` if all failed) while `llm_usage_events` preserves the full attempt history (e.g., Gemini timeout -> Groq fallback).
3. **Resumed HITL Turns**: `approval_wait_ms` remains distinct from active execution `duration_ms`; resuming an approval starts a child span under the same `agent_run_id` / `trace_id` rather than overwriting prior node latencies.
4. **Failure Isolation**: Telemetry persistence (`llm_usage_events`) and external export (`Langfuse`) catch and log all exceptions internally — **never failing a user request**.

---

## 4. Database Schema Changes (`0009_evaluation_and_observability`)

### 4.1 Reuse vs. New Tables
- **Reused without duplication**: `agent_runs`, `tool_executions`, `security_events`, `approval_requests`, `approval_audit_logs`, `research_reports`, `research_sources`.
- **Additive columns on `agent_runs`** (nullable, non-breaking):
  - `trace_id: VARCHAR(64)` (indexed) — correlates local spans, `llm_usage_events`, and optional Langfuse trace URL.
  - `estimated_cost_usd: FLOAT` — nullable sum of reliably priced `llm_usage_events` for the run (`NULL` when unknown).
- **New tables** (all additive, reversible in `downgrade()`):
  1. **`evaluation_datasets`**:
     - `id (UUID PK)`, `name (VARCHAR 128)`, `version (VARCHAR 32)`, `category (VARCHAR 32: knowledge|operations|research|security|mixed)`, `description (TEXT)`, `checksum_sha256 (VARCHAR 64)`, `case_count (INT)`, `created_at (TIMESTAMPTZ)`.
     - Constraints: `UNIQUE(name, version)`.
  2. **`evaluation_cases`**:
     - `id (UUID PK)`, `dataset_id (UUID FK -> evaluation_datasets.id CASCADE)`, `case_identifier (VARCHAR 128)`, `category (VARCHAR 32)`, `input_payload (JSONB, bounded <=16KB)`, `expected_outcome (JSONB)`, `expected_sources (JSONB)`, `metadata_json (JSONB)`, `created_at (TIMESTAMPTZ)`.
     - Constraints: `UNIQUE(dataset_id, case_identifier)`, `INDEX(dataset_id, category)`.
  3. **`evaluation_runs`**:
     - `id (UUID PK)`, `dataset_id (UUID FK -> evaluation_datasets.id RESTRICT)`, `triggered_by_user_id (UUID FK -> users.id SET NULL)`, `status (VARCHAR 32: queued|running|completed|failed|cancelled)`, `eval_mode (VARCHAR 32: deterministic|ragas_live|live_agent)`, `dataset_version (VARCHAR 32)`, `code_revision (VARCHAR 64)`, `model_configuration (JSONB)`, `summary_metrics (JSONB)`, `total_cases (INT)`, `passed_cases (INT)`, `failed_cases (INT)`, `total_tokens (INT NULL)`, `estimated_cost_usd (FLOAT NULL)`, `error_summary (VARCHAR 500 NULL)`, `baseline_run_id (UUID FK -> evaluation_runs.id SET NULL)`, `langfuse_trace_url (VARCHAR 512 NULL)`, `started_at (TIMESTAMPTZ NULL)`, `completed_at (TIMESTAMPTZ NULL)`, `created_at (TIMESTAMPTZ)`.
     - Constraints: `CHECK(status IN ...)`, `INDEX(status, created_at)`, `INDEX(dataset_id, created_at)`.
  4. **`evaluation_results`**:
     - `id (UUID PK)`, `evaluation_run_id (UUID FK -> evaluation_runs.id CASCADE)`, `evaluation_case_id (UUID FK -> evaluation_cases.id CASCADE)`, `case_identifier (VARCHAR 128)`, `metric_name (VARCHAR 64)`, `metric_tier (VARCHAR 24: deterministic|heuristic|llm_judge)`, `metric_value (FLOAT NULL)`, `pass_fail (BOOLEAN)`, `threshold (FLOAT NULL)`, `duration_ms (INT)`, `details_json (JSONB, bounded)`, `created_at (TIMESTAMPTZ)`.
     - Constraints: `UNIQUE(evaluation_run_id, evaluation_case_id, metric_name)` (idempotent persistence!), `INDEX(evaluation_run_id, metric_name)`.
  5. **`llm_usage_events`**:
     - `id (UUID PK)`, `idempotency_key (VARCHAR 96 UNIQUE)` (prevents duplicate ingestion on retry), `agent_run_id (UUID FK -> agent_runs.id CASCADE NULL)`, `evaluation_run_id (UUID FK -> evaluation_runs.id CASCADE NULL)`, `user_id (UUID FK -> users.id SET NULL NULL)`, `trace_id (VARCHAR 64 INDEX)`, `span_id (VARCHAR 64)`, `parent_span_id (VARCHAR 64 NULL)`, `node_name (VARCHAR 64 NULL)`, `call_type (VARCHAR 32: chat|structured|embedding|eval_judge)`, `provider (VARCHAR 32)`, `model (VARCHAR 128)`, `attempt_number (INT)`, `is_fallback (BOOLEAN)`, `status (VARCHAR 32: succeeded|timeout|rate_limited|provider_error|cancelled|abandoned)`, `safe_error_category (VARCHAR 64 NULL)`, `input_tokens (INT NULL)`, `output_tokens (INT NULL)`, `total_tokens (INT NULL)`, `usage_source (VARCHAR 24: provider_reported|estimated|unavailable)`, `estimated_cost_usd (FLOAT NULL)`, `latency_ms (INT)`, `created_at (TIMESTAMPTZ INDEX)`.

*(Note: Historical `evaluation_runs` and `evaluation_results` are append-only; no endpoint permits mutating completed evaluation metrics without creating a new run.)*

---

## 5. Evaluation Metrics & Definitions

Metrics are strictly separated into three tiers so heuristic proxies are never misrepresented as human or LLM-judge truth:

### 5.1 Tier 1 — Deterministic Metrics (Offline, Zero LLM Calls)
- **Retrieval Quality** (evaluated at configurable `K ∈ {3, 5, 10}` using stable `document_id`/`chunk_id` labels against isolated synthetic fixtures):
  - `recall_at_k`: $|\text{Relevant} \cap \text{Top-}K| / |\text{Relevant}|$ (1.0 when `Relevant` is empty and no false grounding expected).
  - `precision_at_k`: $|\text{Relevant} \cap \text{Top-}K| / K$.
  - `mrr`: Reciprocal rank $1 / r$ of the first relevant result in Top-$K$ ($0.0$ if none).
  - `hit_rate_at_k`: $1.0$ if $|\text{Relevant} \cap \text{Top-}K| \ge 1$, else $0.0$.
  - `citation_validity`: Fraction of cited `[EV-*]` / `[SRC-*]` references that exist in the supplied pool, belong to `owner_user_id` completed docs (or verified search sources), and match valid indices.
  - `permission_isolation`: $1.0$ iff zero cross-user chunks/documents/records appear in retrieval results or citations (`0.0` immediately fails the security gate).
  - `insufficient_evidence_accuracy`: Exact match of `answer_status == "insufficient_evidence"` (or `research_status == "insufficient_evidence"`) on negative/unsupported cases.
- **Agent, Tool, Approval, Research & Security Correctness**:
  - `intent_accuracy`, `workflow_routing_accuracy`, `tool_selection_accuracy`, `tool_argument_validity` (Pydantic schema + expected argument assertions), `tool_execution_success`, `workflow_completion_rate` (asserting expected domain outcome, **not** HTTP 200), `approval_enforcement_accuracy` (no direct execution of `request_refund`/`create_support_ticket`, expiry/rejection/argument-mismatch invalidation, checkpoint resume recovery), `research_report_validity` (schema + deduplicated URLs + partial failure handling), `security_guardrail_accuracy` (prompt injection, secret input, outbound query blocking, PII redaction, rate-limit `429`).

### 5.2 Tier 2 — Heuristic Metrics (Offline, Explicitly Labeled Heuristic)
- `heuristic_groundedness`: Deterministic lexical/numeric/claim-overlap ratio between answer sentences and cited evidence excerpts + absence of banned external-knowledge patterns. Explicitly documented as a structural proxy, **not** equivalent to semantic entailment or human judgment.
- `heuristic_answer_relevance`: Keyword/entity coverage between user question and non-refusal answer.
- `heuristic_unsupported_claim_rate`: Ratio of factual sentences lacking citation markers or lexical overlap with cited chunks.

### 5.3 Tier 3 — Optional LLM-as-a-Judge Metrics (Ragas, Explicitly Enabled & Cost-Bounded)
- Uses **Ragas** (`ragas>=0.2`, `ADR-002`) wrapped around `ChatLiteLLM` (`LITELLM_EVAL_MODEL`, default `gemini/gemini-2.5-flash` or `gemini/gemini-3.5-flash-lite`) via `LangchainLLMWrapper`.
- Metrics: `ragas_faithfulness`, `ragas_answer_relevancy`, `ragas_context_precision`, `ragas_context_recall`.
- Disabled by default (`EVAL_LLM_JUDGE_ENABLED=false`); gated by `EVAL_MAX_LIVE_REQUESTS` and `EVAL_MAX_ESTIMATED_COST_USD`, with documented judge-bias limitations (verbosity bias, self-preference when Gemini judges Gemini, non-determinism).

---

## 6. Security, Privacy & Redaction Boundaries

1. **Fixing `total_tokens` Redaction Without Weakening Secret Protection**:
   - Update `_redact_value()` in [logging.py](file:///f:/ai-company-operations-copilot/backend/app/core/logging.py) with an explicit allowlist of non-sensitive numeric telemetry keys (`input_tokens`, `output_tokens`, `total_tokens`, `token_count`, `knowledge_max_answer_tokens`, `research_max_report_tokens`, `llm_max_output_tokens`) verified to hold `int`/`float`/`None` before applying `_SENSITIVE_KEY_PATTERN`. Raw strings matching bearer/API key patterns remain scrubbed everywhere.
2. **External Tracing Privacy Default**:
   - `LANGFUSE_INCLUDE_TEXT_PAYLOADS=false` by default: external Langfuse spans receive only IDs (`trace_id`, `span_id`, `agent_run_id`, `request_id`), node names, provider/model, token counts, latency, sanitized `error_category`, and guardrail outcome — **never** raw user prompts, document chunks, PII, business records, JWTs, or tool arguments unless explicitly opted in.
3. **Evaluation & Analytics RBAC**:
   - All `/api/v1/evaluations/*` and `/api/v1/analytics/*` routes require `require_admin` (`403` for employees, `401` for unauthenticated).
   - Bounded date ranges (e.g. max 90 days), strict pagination (`le=100`), Pydantic `extra="forbid"`, rate limiting (`rate_limit_eval_per_window`), and duplicate-run prevention (idempotency/active-run guard).
   - Live evaluation mode explicitly prohibits mutating tools (`request_refund`, `create_support_ticket` stop at proposal or run in isolated test harness) and enforces request/cost ceilings.

---

## 7. Langfuse Deployment Strategy

| Option | Pros | Cons in Current `3.76 GiB` Environment | Decision |
|---|---|---|---|
| **A: Always-On Langfuse Cloud** | Zero local RAM | Hard external dependency; free-tier/privacy constraints offline | Not default |
| **B: Full Self-Hosted Langfuse in Compose** | Local data residency | Langfuse v3/v4 requires ClickHouse + Postgres + Redis + MinIO (~2–4+ GB extra RAM), which would OOM/swap-thrash the `3.76 GiB` WSL2 VM | **Rejected for default Compose** |
| **C: Local Structured Tracing + Optional Langfuse Export** | Works 100% offline, zero extra containers, feeds local DB & `/evaluations` UI directly, enables Cloud or external Langfuse via env toggle | External trace link requires `LANGFUSE_ENABLED=true` + keys | **Selected (Recommended)** |

- **Implementation Plan**: Use the official `langfuse` Python SDK (`get_client()`, OpenTelemetry spans) behind a lazy optional adapter (`app/observability/langfuse_adapter.py`). When `LANGFUSE_ENABLED=false` or credentials are absent/unreachable, the adapter acts as a zero-overhead no-op while local `llm_usage_events` + JSON logs remain 100% functional. Export uses bounded timeouts (`LANGFUSE_FLUSH_TIMEOUT_SECONDS=2.0`), configurable sampling (`LANGFUSE_SAMPLE_RATE=1.0`), and isolated exception handling.

---

## 8. Expected Resource Consumption & Deferred Issues Plan

### 8.1 Resource Envelope (`docker-compose.yml`)
- **Zero new containers added** to default `docker-compose.yml` (`postgres 512m` + `redis 256m` + `backend 1024m` + `worker 512m` + `frontend 256m` = `2.5 GiB` total caps).
- **Dependency footprint**:
  - Core observability & deterministic/heuristic evaluation run with **zero new heavy packages** in the hot request path.
  - `langfuse` SDK is lazy-imported only when `LANGFUSE_ENABLED=true`.
  - **Ragas (`ragas>=0.2`)**: Because `ragas` transitively pulls `datasets` and `pyarrow`, Stage 2 will first verify dependency resolution and memory impact alongside `langchain-core==1.9.3` in an isolated build before choosing between pinning `ragas` cleanly in `requirements.txt` (with lazy import inside `evaluation/metrics/ragas_judge.py`) or isolating optional LLM-judge extras.
- **Evaluation Background Execution**:
  - Long-running API-triggered evaluation runs execute asynchronously in a bounded background runner (or Celery `worker` when `eval_mode` requires worker offload) with concurrency capped (`EVAL_MAX_CONCURRENCY=2`), per-case timeouts, and active-run deduplication so `backend` stays well below `1024m`.

### 8.2 Phase 9.12 Deferred Technical Issues Disposition
1. **`total_tokens` log over-redaction**: **Fix in Stage 1** (`logging.py` numeric token allowlist).
2. **`ResearchReportStatus` checkpoint deserialization warning**: **Fix in Stage 1** (`nodes.py` using `report.model_dump(mode="json")` so `StrEnum` serializes cleanly as `str`).
3. **LLM executor work continuing after provider timeouts**: **Mitigate in Stage 1** (bounded dedicated `ThreadPoolExecutor` / explicit `abandoned_executor` tracking in `llm_usage_events` + `gateway.py`; already partially mitigated in Phase 8.2 by cancelling `invoke_task` on `CancelledError`).
4. **Tavily monthly credit budget enforcement**: **Fix in Stage 1/3** (add Redis/DB monthly counter or `research_monthly_credit_budget` alongside hourly/daily counters in `rate_limiter.py`).
5. **Checkpoint retention & cleanup**: **Document & add safe dry-run/CLI tool or keep as bounded documented runbook** (never delete existing checkpoints without backup + explicit retention window + approval, per `docs/DATABASE.md` §2).
6. **Full-project strict Mypy under `3.76 GiB` WSL2**: Run `mypy app tests` with `--cache-fine-grained` / staged module groups or `docker run --memory 1536m` only when idle containers are paused/minimized, and document exact scope honestly in test reports.

---

## 9. Testing Strategy

All tests execute strictly through [scripts/run-tests.ps1](file:///f:/ai-company-operations-copilot/scripts/run-tests.ps1) against `copilot_test` (`copilot_test_runner`), Redis DB `/1` (`copilot_test:`), and temporary `TEST_DATA_DIR` — never touching `copilot_db`, `/0`, `/app/data`, or backups:
- **Stage 1 Tests**: Unit tests for `total_tokens` logging allowlist, `TraceContext` propagation, `cost_usd` calculation & null semantics, `LangfuseAdapter` disabled/failing/redaction behavior, `ResearchReportStatus` JSON serialization without checkpoint warnings, and Tavily monthly budget enforcement.
- **Stage 2 Tests**: Unit tests for `Recall@K`, `Precision@K`, `MRR`, `HitRate@K`, Citation Validity, Permission Isolation, Heuristic Groundedness, Agent/Tool/Approval/Research evaluation cases, dataset schema validation, JSON/Markdown report & baseline diff generation (100% deterministic/mocked).
- **Stage 3 Tests**: Integration + Security tests for Alembic `0009` upgrade/downgrade on `copilot_test`, `evaluation_runs` / `evaluation_results` / `llm_usage_events` idempotent persistence, Admin-only RBAC (`403` for employees), date/pagination bounds, rate limiting, and zero cross-user leakage.
- **Stage 4 Tests**: Frontend `tsc -b --noEmit`, Vitest tests for `/evaluations` (loading, empty, error states, metric formatting, unavailable vs zero rendering, Admin-only route/nav visibility), and Vite production build.
- **Stage 5 Verification**: Full isolated `ruff`, `unit`, `integration`, `security`, `frontend`, live `/health` & `/readiness`, and exact `copilot_db` row-count preservation check.

---

## 10. Risks, Mitigations & Staged Implementation Plan

| Risk | Mitigation |
|---|---|
| `ragas` / `datasets` / `pyarrow` dependency bloat or `langchain-core==1.9.3` conflict | Lazy import in `ragas_judge.py`; verify wheel compatibility in Stage 2 before committing; keep Tier 1/2 deterministic metrics dependency-free |
| Telemetry writes failing or slowing down `/agents/run` | Separate non-blocking helper with exception isolation and `idempotency_key`; never abort user responses on telemetry error |
| Accidental paid Gemini/Groq/Tavily calls during tests or builds | Default `eval_mode=deterministic`; live/Ragas judge gated by explicit opt-in flags + request/cost caps + `.env.test` blank API keys |
| Schema migration affecting `copilot_db` | Backup `scripts/backup.ps1` required before running `alembic upgrade head` on `copilot_db`; verify `0009` upgrade + downgrade on `copilot_test` first |

### Staged Implementation Sequence (Gated by Approval After Each Stage)
- **Stage 0 (Current)**: Repository audit and `docs/phase9-architecture.md` — **awaiting approval**.
- **Stage 1**: Observability foundation (`observability/`, `gateway.py` instrumentation, `logging.py` `total_tokens` fix, `nodes.py` `ResearchReportStatus` serialization fix, optional Langfuse adapter, unit/integration tests).
- **Stage 2**: Evaluation framework (`evaluation/` deterministic & heuristic metrics, optional Ragas adapter, versioned synthetic datasets in `evaluation/datasets/`, CLI runner & JSON/Markdown reporters, unit/eval tests).
- **Stage 3**: Persistence & Admin APIs (`0009` migration, `evaluation_*` & `llm_usage_events` models/repos/services, Admin `/evaluations` & `/analytics` endpoints, integration & security tests).
- **Stage 4**: Frontend Evaluation & Analytics dashboard (enable `/evaluations` nav/route for Admins, Overview / LLM Usage / RAG Quality / Agent Performance / Evaluation Runs / Tracing tabs, Vitest & build).
- **Stage 5**: Hardening, documentation (`phase9-evaluation-guide.md`, `phase9-observability-guide.md`, `phase9-results.md`, `.env.example`, `README.md`, `CHANGELOG.md`), full isolated verification, and final acceptance report.

### Decisions Requiring User Approval Before Stage 1
1. **Approve `Option C` Langfuse Strategy**: Local structured tracing + PostgreSQL `llm_usage_events` + optional lazy Langfuse SDK export (`LANGFUSE_ENABLED=false` by default, metadata-only unless `LANGFUSE_INCLUDE_TEXT_PAYLOADS=true`).
2. **Approve Ragas Packaging Strategy**: Keep Tier 1 (deterministic) and Tier 2 (heuristic) RAG/Agent evaluation 100% dependency-free, and integrate Ragas lazily as the sole Tier-3 LLM-as-a-judge framework (`ADR-002`) after confirming wheel compatibility with `langchain-core==1.9.3` in Stage 2.
3. **Approve Additive `0009` Schema**: Adding `evaluation_datasets`, `evaluation_cases`, `evaluation_runs`, `evaluation_results`, `llm_usage_events`, plus `trace_id` & `estimated_cost_usd` on `agent_runs`.
4. **Approve Deferred Issues Scope**: Fix #1 (`ResearchReportStatus` JSON serialization), #2 (`total_tokens` redaction), #3 (executor tracking), and #5 (Tavily monthly budget) in Phase 9, while keeping #4 (automated checkpoint pruning) as a manual/dry-run-only CLI or documented pre-production policy unless you want pruning enabled.
