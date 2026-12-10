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
