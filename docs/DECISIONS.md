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
- **Context:** Live API testing against configured project credentials confirmed `gemini/gemini-2.5-flash` returns HTTP `404 NOT_FOUND` on `generateContent` for this key ("no longer available to new users; update to `models/gemini-3.5-flash-lite`"), and `gemini/gemini-3.5-flash-lite` requires `litellm.drop_params = True` so LiteLLM omits unsupported `temperature`. On Groq, `groq/llama-3.3-70b-versatile` is unavailable on the configured account and reports `supports_function_calling=False` / `supports_response_schema=False` in `litellm==1.113.1`, whereas `groq/openai/gpt-oss-20b` reports full support (`True` / `True`) and passed live tool/structured checks.
- **Decision:** Default `LLM_PRIMARY_MODEL` to `gemini/gemini-3.5-flash-lite` and `LLM_FALLBACK_MODEL` to `groq/openai/gpt-oss-20b` (preserving backward-compatible `LITELLM_*` env aliases), with `litellm.drop_params = True`.
- **Consequences:** Both primary and fallback providers support tool calling and JSON schema structured outputs cleanly; capability guards prevent silent failover if an operator overrides `LLM_FALLBACK_MODEL` to an incompatible model.

## ADR-015: Stateless Phase 3 `StateGraph` Telemetry Without Phase 6 Checkpoints or Raw CoT Storage
- **Context:** Full multi-turn conversation threads and durable graph checkpointing (`AsyncPostgresSaver`) belong to Phase 6, while Phase 3 requires execution observability and workflow state bounds.
- **Decision:** Keep Phase 3 `StateGraph` single-turn and stateless (`AgentState` TypedDict with `add_messages` reducer), and persist only non-sensitive run/tool telemetry (`agent_runs`, `tool_executions`) without storing raw prompts, tool arguments, or hidden chain-of-thought.
- **Consequences:** Satisfies security and Phase-gating boundaries cleanly; Phase 4–6 can attach retrieval, memory, and HITL checkpoints cleanly onto the same `LiteLLMGateway` and `ToolRegistry`.
