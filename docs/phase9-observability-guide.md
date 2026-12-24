# Phase 9 Observability, Telemetry & Reliability Guide

## 1. Observability Architecture & Correlation Hierarchy

Phase 9 instruments execution across FastAPI, LangGraph workflows, hybrid retrieval, controlled tools, HITL approvals, and `LiteLLMGateway` using monotonic millisecond timing and async `contextvars` propagation:

```text
FastAPI Request (request_id, user_id)
  └── Agent Run (agent_run_id, conversation_id, trace_id)
        └── LangGraph Workflow (thread_id)
              └── Workflow Node (span_id, parent_span_id)
                    ├── Retrieval Operation (FAISS + BM25 + RRF counts)
                    ├── LLM Invocation (invocation_id, attempt_number, repair_attempt)
                    ├── Controlled Tool Execution (tool_execution_id)
                    └── HITL Approval Event (approval_request_id)
```

Key guarantees:
- **Zero Request-Breaking Telemetry**: `ObservabilityTracer` and `PostgresTelemetrySink` isolate queue/export/database failures (`TELEMETRY_MAX_QUEUE_SIZE=1000`, bounded timeouts) so telemetry errors never fail AI workflows.
- **No Double Counting**: Retries, provider fallbacks, structured JSON repair attempts, and secondary abandoned-executor notifications (`abandoned_executor_thread=true`, `counts_toward_totals=false`) are tracked individually without inflating physical request counts or workflow totals.
- **Unknown Is Not Zero**: Missing token counts (`null`) and uncalculable USD costs (`null`) are persisted and reported as `NULL`/`Unknown`, never coerced to `0`.

## 2. Read-Only Telemetry Endpoint (`GET /api/v1/evaluations/telemetry/events`)

Admin-protected endpoint (`HTTP 401` unauthenticated, `HTTP 403` non-admin) backed by PostgreSQL `llm_usage_events` indexes and stable ordering (`created_at DESC, attempt_number DESC, id DESC`):

- **Pagination**: `limit` (`1..100`, default `25`), `offset` (`0..10000`, default `0`).
- **Date Bounds**: `start_date` and `end_date` (UTC, max `90`-day window; defaults to last 30 UTC days).
- **Validated Filters**: `trace_id`, `request_id`, `agent_run_id`, `invocation_id`, `provider`, `model`, `status` (`^[A-Za-z0-9_./:-]{1,128}$` character allowlist; invalid characters or windows > 90 days return `HTTP 400`).
- **Sanitized Metadata Only**: Exposes correlation IDs, provider/model, attempt/repair/retry/fallback flags, `abandoned_executor_thread`, `counts_toward_totals`, latency, nullable tokens, nullable `estimated_cost_usd`, `cost_status`, `usage_source`, and `sanitize_log_text`-scrubbed `error_category`/`operation_name`. Never returns prompts, responses, document text, PII, JWTs, or API keys.

## 3. Optional Langfuse Integration & Compatibility

`LANGFUSE_ENABLED=false` and `LANGFUSE_INCLUDE_TEXT_PAYLOADS=false` remain disabled by default.

- **Inspected Container Packages**: Python `3.12.16`, `pydantic==2.14.4`, `langchain-core==1.9.3`, `langgraph==1.3.1`, `langchain-litellm==0.12.0`, `litellm==1.113.1`, `fastapi==0.166.0`, `opentelemetry-api==1.46.2`, `opentelemetry-sdk=not installed`, `langfuse=not installed`.
- **SDK Compatibility Assessment**: [`langfuse_adapter.py`](../backend/app/observability/langfuse_adapter.py) targets the **Langfuse Python SDK v2** API (`Langfuse(...)`, `client.generation(...)`, `client.span(...)`, `client.flush()`, `client.shutdown()`) with lazy `importlib`, bounded `collections.deque(maxlen=langfuse_max_queue_size)`, `timeout=3.0s`, configurable sampling (`LANGFUSE_SAMPLE_RATE`), and `sanitize_telemetry_attributes(...)`. Recommended compatible SDK version: **`langfuse>=2.50,<3.0`**. *(Note: Langfuse v3 switches to an OpenTelemetry-based SDK requiring 32-char lowercase hex trace IDs rather than standard UUID strings and replaces `client.generation()`/`client.span()` signatures.)*
- **Resource & Privacy Impact**: Disabled mode imposes zero network I/O and zero added container RAM. If enabled later, expect ~15–30 MiB client buffer overhead; prompts/outputs remain redacted unless `LANGFUSE_INCLUDE_TEXT_PAYLOADS=true` is explicitly opted in (not recommended if documents or customer records contain sensitive content).
- **Enabling Langfuse Cloud (Optional)**:
  1. Install `langfuse>=2.50,<3.0` inside `backend/requirements.txt` (requires explicit approval before image rebuild).
  2. Set `LANGFUSE_ENABLED=true`, `LANGFUSE_HOST=https://cloud.langfuse.com`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_SECRET_KEY`.
  3. Keep `LANGFUSE_INCLUDE_TEXT_PAYLOADS=false` unless testing on strictly non-sensitive fixtures.

## 4. Optional Ragas LLM-as-a-Judge Compatibility

[`ragas_judge.py`](../backend/app/evaluation/metrics/ragas_judge.py) keeps `EVAL_LLM_JUDGE_ENABLED=false` by default so Tier 1 deterministic and Tier 2 heuristic offline evaluations run with zero extra dependencies or paid API calls.

- **Recommended Compatible Version**: **`ragas>=0.2.14`** (tested contract target alongside `pydantic==2.14.4` and `langchain-core==1.9.3`).
- **Required Transitive Dependencies & Memory Impact**: Installing `ragas` brings in `datasets`, `pyarrow`, `pandas`, and HuggingFace utilities (~300–350 MiB additional image size and ~150–250 MiB peak RSS when importing judge evaluators, requiring careful memory budgeting inside the `1 GiB` backend container).
- **Cost & Behavior**: Disabled Ragas metrics (`ragas_faithfulness`, `ragas_answer_relevancy`, `ragas_context_precision`, `ragas_context_recall`) are always recorded as `status=skipped`, never `0.0` or `passed`. Enabling requires `EVAL_LLM_JUDGE_ENABLED=true`, explicit judge credentials (`LITELLM_EVAL_MODEL`), and approval for paid API billing.

## 5. Tavily Monthly Budget Enforcement

In addition to per-user hourly (`RESEARCH_USER_MAX_SEARCHES_PER_HOUR=40`) and global daily (`RESEARCH_GLOBAL_DAILY_SEARCH_BUDGET=250`) caps, [`rate_limiter.py`](../backend/app/security/rate_limiter.py) enforces an atomic **UTC monthly application-level credit budget**:

- **Env Variable**: `RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET` (default `1000`, range `1..100000`).
- **Redis Key & TTL**: `{REDIS_KEY_PREFIX}rq:global_month:{YYYYMM}` expiring automatically at the end of the current UTC month (+1 hour buffer).
- **Atomic Concurrency & Retry Accounting**: A 3-key Redis Lua script (`_ATOMIC_BUDGET_CONSUME_LUA`) checks and increments hourly, daily, and monthly counters in one atomic step (`basic` = 1 credit unit, `advanced` = 2 credit units). Additional retry attempts after initial reservation are recorded non-destructively via `record_research_retry_usage(...)`.
- **Fail-Closed & Error Distinction**: Returns `global_monthly_budget_exceeded` when exhausted and fails closed (`security_control_unavailable`) if Redis is unreachable when `RATE_LIMIT_FAIL_CLOSED=true`. Application-tracked credits approximate search usage and do not replace provider billing dashboards.

## 6. Retention Policies & Dry-Run Inspection CLI

Automatic deletion/pruning is **disabled** (`automatic_cleanup_enabled: false`). A read-only dry-run CLI inspects table growth safely without `DELETE`, `UPDATE`, or `TRUNCATE`:

```powershell
docker compose exec -T backend python -m app.cli.inspect_retention
```

Proposed small-production retention windows and `copilot_db` baseline (`2026-12-23T19:39Z`):

| Table | Proposed Retention | Current Rows | Disk Bytes | Dry-Run Candidates | Protection Rule |
|---|---:|---:|---:|---:|---|
| `llm_usage_events` | 90 days | 0 | 106,496 | 0 | Timestamp cutoff only |
| `evaluation_runs` | 180 days | 2 | 147,456 | 0 | Excludes `pending` / `running` |
| `evaluation_results` | 180 days | 528 | 360,448 | 0 | Follows `evaluation_runs` cutoff |
| `agent_runs` | 180 days | 11 | 212,992 | 0 | Excludes `running`, `awaiting_approval`, and approval-linked runs |
| `security_events` | 90 days | 10 | 163,840 | 0 | Timestamp cutoff only |
| `checkpoints` | 90 days | 179 | 851,968 | 113 | Excludes active/pending-approval/recent `conversations.thread_id` (`57`) and recent/active `run-<agent_run_id>` (`9`) |
| `checkpoint_blobs` | 90 days | 615 | 589,824 | 399 | Same `thread_id` protection |
| `checkpoint_writes` | 90 days | 3,337 | 2,195,456 | 2,114 | Same `thread_id` protection |

## 7. Redis, Host & Production Sizing Reliability

- **Redis Timeouts & Health Checks**: [`RedisManager`](../backend/app/db/redis.py) configures `socket_connect_timeout`, `socket_timeout` (`REDIS_OPERATION_TIMEOUT_SECONDS=3.0` runtime default, `5.0s` isolated test teardown in `tests/conftest.py`), `retry_on_timeout=True`, and `health_check_interval=30` to prevent idle socket stalls across long test suites and constrained WSL2/Docker hosts.
- **Process Reaping (`init: true`) & Argon2id Tuning (Stage 5.1)**: `docker-compose.yml` enables `init: true` on `backend`, `worker`, and `frontend` so container restarts cleanly reap child processes. [`security.py`](../backend/app/core/security.py) uses OWASP baseline Argon2id parameters (`time_cost=2, memory_cost=19456, parallelism=1`) with lazy dummy-hash initialization and transparent `verify_and_update()` in-place rehash on login, eliminating `64 MiB x 4` swap contention on constrained hosts while preserving existing user passwords.
- **Sequential Host Execution**: On 8 GiB Windows/WSL2 hosts (`~477 MiB` free RAM during full Docker stack operation), heavy tasks must run **sequentially** (`scripts/run-tests.ps1` runs suites sequentially; `frontend/vite.config.ts` sets `fileParallelism: false`, reducing Vitest duration from `466.5s` with contention timeouts to `68.5s–80.6s` with `32/32` passing).
- **Recommended Sizing**:
  - **Local Dev**: 8 GiB host RAM minimum (16 GiB recommended); `postgres` 512 MiB, `redis` 256 MiB, `backend` 1 GiB, `worker` 512 MiB, `frontend` 256 MiB (note cold Vite compilation in 256 MiB dev container took `~261.8s`, whereas built static frontend assets eliminate dev-server memory overhead).
  - **Small Production (Phase 10 target)**: `4 GB` RAM (`t3.medium` or equivalent) strongly recommended over `2 GB` when running PostgreSQL + Redis + FastAPI + Celery worker + Nginx TLS concurrently without swap thrashing.
