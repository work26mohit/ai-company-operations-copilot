# Architecture Decision Records (ADRs)

All decisions below were established during **Phase 0** and govern Phase 1–10 implementation unless explicitly revised.

---

## ADR-001: Modular Monolith Over Microservices
- **Context:** The platform combines auth, document ingestion, hybrid retrieval, multi-agent orchestration, approvals, and evaluation.
- **Decision:** Build a single FastAPI modular monolith with strict internal package boundaries (`api/`, `services/`, `repositories/`, `agents/`, `tools/`, `retrieval/`), backed by PostgreSQL and Redis.
- **Consequences:** Eliminates inter-service RPC overhead, simplifies transactional integrity (e.g., `approval_requests` + `agent_runs`), lowers EC2 RAM/cost footprint, and keeps future extraction possible if a component scales independently.

## ADR-002: Choose Ragas Over DeepEval for Evaluation
- **Context:** Project standards require selecting either **Ragas** or **DeepEval** (not both without strong justification).
- **Decision:** Use **Ragas** as the sole evaluation framework, configured with LiteLLM (`ChatLiteLLM`) as the judge model and integrated with Langfuse experiment scoring.
- **Consequences:** Strong native coverage for both hybrid RAG retrieval metrics (`context_precision`, `context_recall`, `faithfulness`, `answer_relevancy`) and agent tool-call metrics, without locking evaluation into OpenAI-only judges or duplicating evaluation dependencies.

## ADR-003: Standardize on `psycopg` v3 as the Single PostgreSQL Driver
- **Context:** SQLAlchemy, Alembic, and `langgraph-checkpoint-postgres` all connect to PostgreSQL. Legacy setups often mix `psycopg2` + `asyncpg`.
- **Decision:** Standardize on **`psycopg[binary,pool]` (Psycopg 3)** across SQLAlchemy async/sync, Alembic migrations, and `AsyncPostgresSaver`.
- **Consequences:** Single driver dependency, full async + sync compatibility, native support required by `langgraph-checkpoint-postgres`.

## ADR-004: Use `pwdlib[argon2]` Instead of `passlib`
- **Context:** `passlib` is unmaintained and breaks with modern `bcrypt` releases and Python 3.12+/3.13 environments.
- **Decision:** Use `pwdlib[argon2]` (Argon2id) for password hashing.
- **Consequences:** Modern, actively maintained, memory-hard hashing without legacy compatibility shims.

## ADR-005: Use `langchain-litellm` Instead of `langchain-community`
- **Context:** `ChatLiteLLM` was historically imported from `langchain-community`, which creates version/Pydantic conflicts with LangChain `1.x`.
- **Decision:** Use the dedicated `langchain-litellm` partner package (`ChatLiteLLM`, `ChatLiteLLMRouter`) built on `langchain-core` `1.x`.
- **Consequences:** Clean dependency tree and stable structured-output / async streaming support.

## ADR-006: Decouple LangGraph Checkpoints From Business Tables
- **Context:** Both LangGraph (`AsyncPostgresSaver`) and application business logic (`agent_runs`, `messages`, `approval_requests`) persist to PostgreSQL.
- **Decision:** Let `langgraph-checkpoint-postgres` exclusively own its internal checkpoint tables, while business tables store clean user-facing summaries, citations, tool audit records, and approval workflows linked by `conversation_id` (`thread_id`) and `agent_run_id`.
- **Consequences:** Prevents duplicated/divergent graph state serialization while preserving relational queries, RBAC filtering, and clean UI history without exposing internal CoT.

## ADR-007: Local FAISS + BM25 + RRF Over Managed Vector Databases
- **Context:** Managed vector databases (Pinecone, Qdrant Cloud, OpenSearch Serverless) add monthly baseline costs and external network hops.
- **Decision:** Run local `faiss-cpu` + `rank-bm25` combined via Reciprocal Rank Fusion (RRF), persisted on local/EBS volume with chunk metadata in PostgreSQL.
- **Consequences:** Zero external vector DB cost, deterministic BM25 lexical matching alongside dense search, and full portability across local Docker and EC2.

## ADR-008: Inline Baseline Security With Dedicated Phase 8 Hardening
- **Context:** The original phase list placed Security in Phase 8 after agent workflows.
- **Decision:** Enforce JWT auth, RBAC, user isolation, input validation, and Pydantic tool schemas inline in Phases 1–6; keep Phase 8 focused on AI/platform hardening (prompt-injection defenses, PII redaction, Redis rate limiting, security audit coverage, adversarial tests).
- **Consequences:** No unauthenticated or unisolated endpoints are ever built, even temporarily.

## ADR-009: Single-EC2 Docker Compose + Nginx Deployment Over Kubernetes
- **Context:** Cost-conscious production target (`https://smartcopilot-ai.duckdns.org`).
- **Decision:** Deploy via Docker Compose + Nginx + Let's Encrypt TLS on a single AWS EC2 instance rather than EKS/ECS/Kubernetes.
- **Consequences:** Predictable low monthly cost (~$22–$40/month baseline depending on instance size) and straightforward maintenance.

## ADR-010: Official `google-genai` SDK (`gemini-embedding-001`) for Embeddings; No Groq Embedding Provider
- **Context:** Official Google documentation lists `gemini-embedding-001` (`2,048` max input tokens, Matryoshka `output_dimensionality` supporting `768`/`1536`/`3072`, max 100 inputs per sync batch) via `google-genai`. Official Groq Console documentation confirms Groq does not host an embeddings endpoint.
- **Decision:** Implement `EmbeddingProvider` protocol with `GeminiEmbeddingProvider` (`gemini-embedding-001`, default `768` dimensions with L2 normalization for cosine similarity via `IndexFlatIP`), and omit any Groq embedding adapter.
- **Consequences:** Verified, up-to-date embedding API integration with clean provider abstraction for future providers without introducing LiteLLM prematurely (reserved for Phase 3).

## ADR-011: Durable Celery + Redis Worker for Document Ingestion (No Celery Beat)
- **Context:** Document parsing and batched Gemini embedding calls can encounter `429` rate limits, network interruptions, or process restarts; holding DB transactions open across external API calls risks pool exhaustion.
- **Decision:** Add a single `worker` Celery service backed by the existing Redis 7 container sharing a named `copilot_data` volume with `backend`, using short pre/post DB transactions and automatic exponential backoff retries.
- **Consequences:** Uploads return `202 Accepted`, transient embedding errors retry durably, mid-processing deletions are checked safely before index writes, and no unnecessary Celery Beat scheduler is introduced.

## ADR-012: Per-User Isolated FAISS + JSON BM25 Indexes (No Pickle)
- **Context:** User data isolation is mandatory, and `pickle` serialization poses arbitrary code execution risks.
- **Decision:** Store isolated `faiss.IndexIDMap2(IndexFlatIP)` + `metadata.json` and `BM25Okapi` `index.json` per `owner_user_id` using atomic temp-file `os.replace()` writes and per-user Redis/thread write locks, backed by PostgreSQL `document_chunks` for full rebuild recovery.
- **Consequences:** Cross-user retrieval leaks are prevented structurally and verified by SQL ownership filtering, incompatible embedding model changes are rejected until reindexed cleanly, and zero `pickle` deserialization occurs.

## ADR-013: In-Process LiteLLM Gateway With Single Retry Ownership and Capability-Gated Fallback
- **Context:** Phase 3 requires multi-provider routing (`Gemini` primary, `Groq` fallback), structured outputs, and controlled tool calling without multiplying retries across `litellm`, `langchain-litellm`, and LangGraph or deploying an unnecessary proxy container.
- **Decision:** Run an in-process `LiteLLMGateway` using `ChatLiteLLM` (`langchain-litellm`), set `litellm.num_retries = 0` and `max_retries = 0` so `LiteLLMGateway._invoke_with_retry` exclusively owns bounded retries, disable startup remote cost-map fetches (`LITELLM_LOCAL_MODEL_COST_MAP=True`), and verify fallback capability via `litellm.supports_function_calling` / `supports_response_schema` before failing over. Never fall back on permanent `401`/`403`/`400`/`404` configuration errors, and never automatically replay an already-executed tool turn on a subsequent LLM failure.
- **Consequences:** Predictable retry latency, safe fallback behavior, zero proxy infrastructure cost, and clean isolation between Phase 2 Gemini embeddings and Phase 3 chat inference.

## ADR-014: Verified Phase 3 Chat Models (`gemini/gemini-3.5-flash-lite` and `groq/openai/gpt-oss-20b`)
- **Context:** Live API testing against configured project credentials confirmed `gemini/gemini-2.5-flash` returns HTTP `404 NOT_FOUND` on `generateContent` for this key ("no longer available to new users; update to `models/gemini-3.5-flash-lite`"), and `litellm.get_supported_openai_params("gemini/gemini-3.5-flash-lite")` excludes `temperature` while keeping `tools` and `response_format`. Setting global `litellm.drop_params = True` can mask missing required tool/schema parameters. On Groq, `groq/llama-3.3-70b-versatile` is unavailable on the configured account and reports `supports_function_calling=False` / `supports_response_schema=False` in `litellm==1.113.1`, whereas `groq/openai/gpt-oss-20b` reports full support (`True` / `True`) and passed live tool/structured checks.
- **Decision:** Default `LLM_PRIMARY_MODEL` to `gemini/gemini-3.5-flash-lite` and `LLM_FALLBACK_MODEL` to `groq/openai/gpt-oss-20b` (preserving backward-compatible `LITELLM_*` env aliases), disable global `drop_params=True`, inspect `get_supported_openai_params` inside `_build_chat_model` to omit only unsupported optional parameters (`temperature`), and enforce primary/fallback `check_model_capabilities` upfront before tool-calling or structured-output calls.
- **Consequences:** Both primary and fallback providers support tool calling and JSON schema structured outputs cleanly; capability guards prevent silent failover or parameter stripping if an operator configures an incompatible model.

## ADR-015: Stateless Phase 3 `StateGraph` Telemetry Without Phase 6 Checkpoints or Raw CoT Storage
- **Context:** Full multi-turn conversation threads and durable graph checkpointing (`AsyncPostgresSaver`) belong to Phase 6, while Phase 3 requires execution observability and workflow state bounds.
- **Decision:** Keep Phase 3 `StateGraph` single-turn and stateless (`AgentState` TypedDict with `add_messages` reducer), and persist only non-sensitive run/tool telemetry (`agent_runs`, `tool_executions`) without storing raw prompts, tool arguments, or hidden chain-of-thought.
- **Consequences:** Satisfies security and Phase-gating boundaries cleanly; Phase 4–6 can attach retrieval, memory, and HITL checkpoints cleanly onto the same `LiteLLMGateway` and `ToolRegistry`.

## ADR-016: Single-Thread Numerical Controls, Index Caching, Prewarmed LLM Runtime & Container Resource Caps
- **Context:** Phase 3.2 profiling on the 4-CPU Windows/WSL2 host identified four concrete bottlenecks: (1) Celery's 15s `celery inspect ping` CLI healthcheck caused `71.21%` idle CPU spikes on `worker-1`, (2) synchronous cold `import litellm` blocked the FastAPI `asyncio` event loop for `54s` (`61s` workflow timeout), (3) unset `OMP_NUM_THREADS`/`OPENBLAS_NUM_THREADS` allowed FAISS to allocate `4` OpenMP threads per process, and (4) `FaissIndexStore.search` and `Bm25IndexStore.search` rebuilt/re-read disk indexes on every query while `HybridRetrieverService` hydrated vector-matched chunks twice from PostgreSQL.
- **Decision:** Replace `celery inspect ping` with a `30s` Python stdlib Redis TCP `PING` + `/proc` worker check; run `--concurrency=1 --prefetch-multiplier=1 --max-tasks-per-child=25`; enforce `FAISS_NUM_THREADS=1` across OpenMP/BLAS env vars and `faiss.omp_set_num_threads(1)`; cache per-user FAISS/BM25 indexes in bounded `OrderedDict` LRU caches keyed by `(root, user_id)` validated against `(st_mtime_ns, st_size)`; eliminate duplicate chunk hydration in `HybridRetrieverService`; prewarm LiteLLM asynchronously off the event loop (`await asyncio.sleep(3)` + `asyncio.to_thread`) with `LITELLM_LOCAL_MODEL_COST_MAP=True`; reuse pooled Redis locks in `locking.py`; cap concurrent agent runs via a per-loop `asyncio.Semaphore` (`AGENT_MAX_CONCURRENT_RUNS=4`); and apply `cpus` / `mem_limit` bounds plus Redis `--maxmemory 192mb --maxmemory-policy noeviction` (`never` `volatile-*` or `allkeys-*` so Celery/auth state cannot be evicted).
- **Consequences:** Idle RAM across all 5 containers dropped from `~524.1 MiB` to `~292 MiB`, post-load RAM dropped from `~812.3 MiB` to `~464 MiB`, worker idle CPU spikes disappeared (`~0.11–0.26%`), `backend` `cpus: 1.5` prevents `/health` starvation during Python `litellm` prewarm imports, and `vitest` runs on host or standalone containers rather than alongside `vite dev` inside `frontend`'s `256m` runtime cap.

## ADR-017: Phase 4 Knowledge Assistant Structured Evidence IDs (`EV-N`), Live DB Citation Validation, and Telemetry Boundaries
- **Context:** Grounded RAG answers must prevent LLM-fabricated filenames/page numbers, resist prompt-injection strings inside uploaded documents, avoid unnecessary duplicate LLM round-trips unless needed, and guarantee that stale/deleted or unauthorized chunks are never cited.
- **Decision:** Reuse `HybridRetrieverService` (`FAISS + BM25 + RRF`) inside a dedicated LangGraph Knowledge subflow (`prepare_knowledge_query -> retrieve_knowledge_evidence -> validate_retrieved_evidence -> generate_grounded_answer -> validate_citations -> format_final_response / handle_insufficient_evidence`). Pack deduplicated chunks up to `KNOWLEDGE_MAX_CONTEXT_CHARS=16000` with deterministic evidence IDs (`EV-1`, `EV-2`, ...), strip `<untrusted_evidence>` / `<evidence>` / `<user_question>` breakout tags, require structured `KnowledgeGroundedOutput(answer, status, citations)` returning only evidence IDs, and resolve those IDs deterministically server-side against both the supplied evidence map and authoritative PostgreSQL `Document`/`DocumentChunk` ownership/status (`verify_available_chunks_for_owner`), allowing at most 1 bounded correction pass before safely returning `insufficient_evidence`. Persist only non-sensitive RAG telemetry columns (`0004_knowledge_telemetry`) and reserve full semantic faithfulness evaluation for Phase 9 Ragas.
- **Consequences:** Forged citation IDs, invented filenames/pages, cross-user chunks, and mid-flight deleted documents cannot appear in final responses; zero raw prompts or excerpts are persisted in `agent_runs`; Knowledge routing reuses cached per-user FAISS/BM25 indexes with 1–2 LLM calls total (no extra query-rewrite LLM call by default).

## ADR-018: Phase 5 Business Authorization Scope, Read-Only Tool Execution & Deterministic Refund Rules
- **Context:** Phase 5 introduces structured relational business entities (`customers`, `orders`, `order_items`, `invoices`, `payments`, `support_tickets`, `refunds`) alongside LLM-driven multi-tool selection. Without strict boundaries, an LLM could be tricked via support ticket text into querying another employee's customer records, executing arbitrary SQL, fabricating monetary amounts, or falsely claiming a mutation occurred.
- **Decision:** Model `owner_user_id` ownership across all business tables (`0005_business_operations`) enforced via `BusinessAccessScope` (`employee` strictly limited to `owner_user_id == current_user.id`; `admin` granted explicit platform read oversight) injected server-side via `ToolExecutionContext` (never exposed in tool JSON schemas). Implement all 8 tools as `read_only=True` parameterized SQLAlchemy services (`BusinessOperationsService`), compute refund eligibility deterministically in `RefundEligibilityService` using `Decimal` math and an injectable UTC clock, wrap tool responses in `<untrusted_tool_output>` with breakout-tag stripping, verify `business_references` deterministically from executed tool JSON in `validate_operations_response`, and block/override unverified data claims or simulated mutations (`read_only_refusal`) while deferring write approvals (`interrupt()`) cleanly to Phase 6.
- **Consequences:** Multi-tool dependent workflows (`get_order -> get_invoice -> get_payment_status -> check_refund_eligibility`) execute predictably and sequentially within `AGENT_MAX_STEPS` / `AGENT_MAX_TOOL_CALLS` / `deadline_monotonic`, zero unverified financial data is returned, and no production multi-tenancy `organizations` table redesign was required before Phase 6.

## ADR-019: Dual-Store Persistent Conversations + PostgreSQL Checkpointer (`AsyncPostgresSaver`)
- **Context:** LangGraph requires durable execution checkpoints (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`) to support multi-turn resumption and `interrupt()` / `Command(resume=...)` across container restarts, whereas application UIs and authorization require clean user-visible history, titles, archive status, and strict privacy.
- **Decision:** Keep LangGraph-managed `AsyncPostgresSaver` (`langgraph-checkpoint-postgres==3.3.0`, bounded `AsyncConnectionPool` `min=1, max=4` initialized once in FastAPI lifespan and isolated from the Celery worker) as the authoritative **workflow execution state store**, while keeping `conversations` + `conversation_messages` (`0006_conversations_and_approvals`) as the authoritative **user-visible display & privacy store** without persisting internal CoT or raw tool credentials. Serialize concurrent turns per `thread_id` with an async Redis non-blocking lock (`lock:thread:{thread_id}`) + Lua compare-and-delete release, trim LLM prompt windows on `HumanMessage` boundaries (`trim_conversation_messages`), and enforce `owner_user_id == current_user.id` (no admin read bypass) on all conversation APIs.
- **Consequences:** Container restarts preserve multi-turn memory and paused approvals cleanly, concurrent turns return `409 Conflict` rather than corrupting checkpoints, and user conversation privacy stays decoupled from admin operational oversight.

## ADR-020: Separation of Duties, Pre-Interrupt Persistence & Idempotent HITL Write Execution
- **Context:** Calling `interrupt()` inside a LangGraph node causes that node to replay from its start when `Command(resume=...)` runs; placing DB inserts inside the `interrupt()` node would create duplicate `ApprovalRequest` rows, and approving/executing without row locks or provenance tracking could race or double-refund orders.
- **Decision:** Isolate pre-interrupt DB creation into `prepare_approval_request` (which commits `ApprovalRequest` + `ApprovalAuditLog` cleanly beforehand), keep `await_human_approval` a pure `interrupt()` node with zero side effects, block direct `ToolRegistry.execute_tool()` calls for `action_classification == "approval_required"` (`request_refund`, `create_support_ticket`), enforce `actor.role == admin` AND `actor.id != owner_user_id` at both API and PostgreSQL `CheckConstraint` layers, lock target `Order` / `Customer` rows (`SELECT ... FOR UPDATE`), re-evaluate live eligibility (`revalidate_business_action`) before execution, and enforce strict DB idempotency via unique `source_approval_id` on `refunds` and `support_tickets` plus `POST /api/v1/approvals/{id}/recover`.
- **Consequences:** Every approved mutation creates at most one synthetic business record across retries, restarts, or crash recovery, expired or invalid approvals cannot mutate records, and full chronological audit logs remain queryable via `/api/v1/approvals/{id}`.

## ADR-021: Tavily Async Basic Search, Dual-Provider Structured Schema Compatibility & Owner-Only Research Persistence
- **Context:** Phase 7 requires a genuine multi-step web research agent reusing existing LangGraph orchestration and `LiteLLMGateway` while preventing uncontrolled Tavily credit burn (`advanced` depth / unconstrained loops), arbitrary SSRF URL fetching, prompt injection from scraped snippets, dual-provider (`gemini/gemini-3.5-flash-lite` vs `groq/openai/gpt-oss-20b`) structured JSON rejections, and premature 60s workflow timeouts.
- **Decision:** Implement an in-process async `TavilySearchProvider` (`https://api.tavily.com/search`, shared FastAPI lifespan `httpx.AsyncClient`, `basic` depth only, `1.0` credit/attempt accounting, pre-search `detect_sensitive_query` PII/credential guard, public `http`/`https` canonical URL deduplication, `RESEARCH_MAX_SEARCH_CALLS=4`, `RESEARCH_MAX_ITERATIONS=2`, bounded `<=2` concurrent searches). Enforce `_require_all_properties` JSON schema generation + Python-side `@field_validator` clipping on `ResearchPlan`, `ResearchEvidenceAssessment`, and `ResearchReportOutput` alongside `RESEARCH_MAX_REPORT_TOKENS=4096`, `RESEARCH_MAX_EXECUTION_SECONDS=120`, and 1 bounded `json_validate_failed` repair retry so both Gemini constrained decoding and Groq strict reasoning+JSON succeed reliably. Persist structured artifacts in `research_reports` and `research_sources` (`0007_research_reports`) with strict owner-only access (`404` to non-owners and admins), and treat external snippets strictly as untrusted data inside `<untrusted_external_evidence>` with server-side `SRC-*` citation validation.
- **Consequences:** Genuine 2-iteration web research, multi-source synthesis, and 0-search contextual follow-ups run deterministically inside existing Docker memory caps (`~801.5 MiB` total), fallback works cleanly across both providers without truncation errors, and cross-user research leakage is blocked at both API and PostgreSQL schema layers.

---

## ADR-013: Phase 8 Multi-Boundary Guardrails, Atomic Quotas & Executor-Timeout Containment
- **Status:** Accepted & Implemented (2026-12-17)
- **Context:** Phase 7 live verification surfaced executor-blocking delays inside `litellm.acompletion`, PostgreSQL checkpoint pool timeouts, container stop hangs under `--reload`, and a need for centralized prompt-injection, PII/Luhn redaction, Redis rate limiting, search quotas, and persistent security audit visibility within the existing Docker memory budget (`768 MiB` backend).
- **Decisions:**
  1. **Deterministic In-Process Security Layer (`app/security/`):** Implement centralized NFKC/zero-width normalization, rule-based direct injection + secret detection, delimiter sanitization, Luhn-checked payment card & Indian/E.164 phone redaction, and `SecurityPolicyEngine` boundaries instead of loading heavy external ML security frameworks (e.g. Presidio/transformers) that would violate memory limits.
  2. **Atomic Lua Redis Rate Limits & Search Quotas:** Enforce per-IP/per-user rate limits (`429` + `Retry-After`, failing closed with `503` on Redis outage) and hourly (`40`) / daily (`250`) Tavily search budgets via atomic Lua scripts.
  3. **Non-Blocking Executor Timeout & Workflow Deadlines:** Replace bare `asyncio.wait_for` around `run_in_executor`-backed LiteLLM calls with bounded `asyncio.wait` + `0.5s` cancel grace + coroutine cleanup callbacks (`_drain_abandoned`), initialize `AIRuntimeReadinessManager` (`GET /api/v1/readiness`) independently of `/health`, enforce `60s` default vs `120s` Research extension only after `classify_intent` without clock reset, add `pending_reconciliation` approval timeout states, and add `--reload-dir app --timeout-graceful-shutdown 5` + `stop_grace_period: 15s` in Compose.
- **Consequences:** All `154` automated tests and live `:8001` checks pass with `0` unawaited warnings, `0` OOMs/restarts, and `~779.3 MiB` 5-container RAM footprint.
