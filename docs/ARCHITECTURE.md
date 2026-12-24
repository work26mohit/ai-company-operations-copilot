# Architecture & Design Specification

> **Status:** Phases 1, 2, 2.1, 3, 3.1, 3.2, 4, 5, 6, 6.1, and 7 implemented (Auth, Knowledge Ingestion/Retrieval, LiteLLM Gateway, LangGraph Foundation & Telemetry, Knowledge Assistant RAG with Citations, Business Operations Agent with Read-Only Lookups & Approval-Gated Writes, Persistent Checkpointed Memory & HITL Approvals, and Multi-Step Research Agent with Tavily Web Search). Phases 8–10 remain **Planned**.  
> See [`docs/API.md`](API.md), [`docs/DATABASE.md`](DATABASE.md), [`docs/SECURITY.md`](SECURITY.md), and [`docs/DECISIONS.md`](DECISIONS.md) for current implemented specifications.

---

## 1. Architectural Style

**AI Company Operations Copilot** uses a **modular monolith** architecture:
- A single **FastAPI** backend process serves REST/streaming endpoints, executes LangGraph workflows, manages hybrid retrieval, and enforces security boundaries.
- **PostgreSQL** handles transactional business data, audit trails, and LangGraph state checkpoints.
- **Redis** handles ephemeral rate-limiting counters and short-lived caching.
- **FAISS + BM25** run in-process against a persistent local volume to avoid managed vector database costs.
- **React + Vite + TypeScript** runs as a Single Page Application (SPA) served by **Nginx**.

Microservices are explicitly avoided at this stage because a single-EC2 modular monolith eliminates cross-service network serialization, distributed tracing complexity, and extra hosting costs while maintaining clean internal module boundaries.

---

## 2. Component Breakdown (22 Core Components)

### Presentation & API Edge
1. **Frontend (React + Vite + TypeScript + Tailwind CSS v4 + React Router + Axios)**
   - Protected routes, auth context, typed API client (`src/services/apiClient.ts`), chat & citation viewer, document upload manager, human approval queue UI, research report viewer, and admin evaluation dashboard.
2. **FastAPI Backend**
   - Clean layered architecture: `api/` (HTTP routes & SSE streaming) → `services/` (business logic) → `repositories/` (SQLAlchemy queries) + `agents/` (LangGraph) + `retrieval/` + `tools/`.

### Identity, Access & Persistence
3. **Authentication**
   - Short-lived JWT access tokens (HS256/RS256) + opaque or signed rotating refresh tokens stored hashed in PostgreSQL (`refresh_tokens`). Passwords hashed with Argon2id via `pwdlib[argon2]`.
4. **User Management & RBAC**
   - Roles: `admin` (user/eval/system management), `operator` (execute operations tools & approve/reject requests within policy), `viewer` (knowledge Q&A & personal document/research access). Strict `user_id` ownership checks on user-scoped resources.
5. **PostgreSQL**
   - Primary relational store for users, sessions, documents metadata, agent run summaries, tool logs, approval requests/events, research reports, evaluations, and audit logs. Uses `psycopg` v3 for both SQLAlchemy and LangGraph checkpoints.
6. **Redis**
   - Sliding-window/token-bucket API rate limiting (per user & IP), short-lived response/embedding metadata cache, and transient locks (e.g., preventing duplicate concurrent approval executions).

### Document Ingestion & Hybrid Retrieval
7. **Document Ingestion**
   - Validates file MIME types, extensions, and max byte size; extracts text (PDF/Markdown/TXT/CSV); cleans and chunks text with overlap; assigns deterministic chunk IDs; stores metadata in PostgreSQL and indexes vectors/tokens asynchronously via FastAPI background tasks (or worker process if heavy load emerges).
8. **FAISS (Dense Vector Index)**
   - Local `faiss-cpu` index persisted to disk (`FAISS_INDEX_PATH`) storing normalized dense embeddings with chunk ID mappings and user/visibility metadata filtering.
9. **BM25 (Sparse Lexical Index)**
   - `rank-bm25` (`BM25Okapi`) lexical index serialized alongside FAISS or rebuilt deterministically from `document_chunks_metadata` on startup/update for exact keyword, SKU, error-code, and policy-ID matching.
10. **Hybrid Retrieval**
    - Queries FAISS (top-$k$ semantic) and BM25 (top-$k$ lexical) in parallel, merges candidates via **Reciprocal Rank Fusion (RRF)**:
      $$\text{RRF}(d) = \sum_{r \in \{\text{FAISS}, \text{BM25}\}} \frac{1}{k + \text{rank}_r(d)}$$
      with optional cross-encoder or lightweight LLM reranking before returning bounded, metadata-filtered chunks.

### Agentic Orchestration & LLM Gateway
11. **LiteLLM Gateway (`langchain-litellm`)**
    - Unified `ChatLiteLLM` gateway (`app/llm/gateway.py`) supporting Google Gemini (`gemini/gemini-3.5-flash-lite` primary), Groq (`groq/openai/gpt-oss-20b` fast fallback), and optional future providers. Enforces single-layer bounded retries (`LLM_MAX_RETRIES=1`), shared workflow `deadline_monotonic` budgeting (`LLM_REQUEST_TIMEOUT_SECONDS=15` primary cap when fallback is active, fallback time reserve, and `asyncio.to_thread` Argon2id + staggered LiteLLM/tiktoken prewarm so startup and auth remain non-blocking), and executor cancellation cleanup for orphaned internal provider coroutines.
12. **LangGraph Orchestration**
    - Typed `TypedDict` / Pydantic `CopilotState` with explicit node functions, conditional routing edges (supervisor/intent router), `recursion_limit` caps, per-node retry policies, and structured outputs (`with_structured_output`).
13. **Knowledge Assistant**
    - Retrieval-augmented node/subgraph querying Hybrid Retrieval, enforcing prompt-injection delimiters (treating retrieved text as untrusted data), and returning structured citations (`document_id`, `chunk_id`, `score`, excerpt).
14. **Operations Agent**
    - Handles operational requests (e.g., ticket lookup/creation, report export, inventory/status checks, controlled notifications). Generates structured tool calls validated against strict Pydantic schemas and RBAC permissions.
15. **Research Agent**
    - Multi-step planner → gatherer (internal retrieval + allowlisted read tools) → verifier → structured report synthesizer. Persists final structured artifacts to `research_reports`.
16. **Controlled Tools**
    - Explicit `@tool` registry with Pydantic input validation, strict read vs. write/sensitive classification, allowlisted domains/operations, output sanitization, and **zero** arbitrary shell execution or raw SQL generation.
17. **Human Approvals (HITL)**
    - Sensitive/mutating tool calls trigger LangGraph `interrupt()` before execution, creating a DB `approval_requests` record. Execution pauses cleanly until an authorized user approves or rejects via API, which records an `approval_events` audit entry and resumes the graph via `Command(resume=...)`.
18. **Persistent Agent State**
    - Managed by `langgraph-checkpoint-postgres` (`AsyncPostgresSaver`) using thread IDs mapped 1:1 to `conversations.id`, supporting pause/resume across HTTP requests and server restarts without duplicating LangGraph's internal graph state in custom business tables.

### Quality, Telemetry & Operations
19. **Evaluation (Ragas)**
    - Offline & API-triggered evaluation pipeline using **Ragas** (`faithfulness`, `answer_relevancy`, `context_precision`, `context_recall`, plus tool-call accuracy) powered by LiteLLM judge models, persisting aggregate and per-sample scores to `evaluation_runs` and `evaluation_results` and syncing scores to Langfuse.
20. **Observability (Langfuse + CloudWatch)**
    - Langfuse Python SDK (OpenTelemetry traces, nested agent/tool spans, token usage, latency, evaluation scores) combined with structured JSON application logging to stdout (collected by Docker / AWS CloudWatch Logs agent).
21. **Docker**
    - Multi-stage builds for FastAPI backend and React/Nginx frontend; single `docker-compose.yml` orchestrating `backend`, `frontend` (or Nginx serving built static assets), `postgres`, and `redis` on an internal bridge network with persistent named volumes.
22. **AWS Deployment**
    - Single AWS EC2 instance behind Nginx reverse proxy with Certbot Let's Encrypt TLS for `https://smartcopilot-ai.duckdns.org`, EBS storage for PostgreSQL + FAISS/BM25 indexes, optional S3 bucket for raw document/index backups, least-privilege IAM role, and CloudWatch log shipping.

---

## 3. Component Communication & Execution Model

```mermaid
sequenceDiagram
    participant UI as React Frontend
    participant API as FastAPI Route
    participant Auth as Auth/RBAC/RateLimit
    participant LG as LangGraph + PostgresSaver
    participant LLM as LiteLLM (Gemini/Groq)
    participant Tool as Controlled Tool / HITL

    UI->>API: POST /api/v1/chat (JWT + prompt)
    API->>Auth: Verify JWT, RBAC, Redis rate limit
    API->>LG: ainvoke / astream_events (thread_id)
    LG->>LLM: Route intent via structured output
    alt Sensitive Tool Call
        LG->>API: interrupt(approval_payload)
        API-->>UI: 200 / SSE: status=awaiting_approval (approval_id)
        Note over UI,API: User reviews action in Approvals UI
        UI->>API: POST /api/v1/approvals/{id}/decision
        API->>LG: Resume graph with Command(resume=decision)
        LG->>Tool: Execute validated tool if approved
    else Read / Knowledge Query
        LG->>Tool: Execute Hybrid Retrieval / read tool
    end
    LG-->>API: Final response + citations + run summary
    API-->>UI: Structured response (no hidden CoT)
```

### Synchronous vs. Asynchronous Boundaries & Phase 6 LangGraph + HITL Routing

```mermaid
flowchart LR
    V["validate_input"] --> C["classify_intent"]
    C -->|general| GR["generate_response"]
    GR -->|tool_calls| ET["execute_tools"]
    ET --> GR
    GR -->|done| FF["format_final_response"]
    C -->|knowledge| PQ["prepare_knowledge_query"]
    PQ --> RK["retrieve_knowledge_evidence"]
    RK -->|has evidence| VE["validate_retrieved_evidence"]
    RK -->|no docs / empty| IE["handle_insufficient_evidence"]
    VE -->|sufficient| GG["generate_grounded_answer"]
    VE -->|not sufficient| IE
    GG -->|insufficient| IE
    GG -->|answered / partial| VC["validate_citations (DB ownership + EV-N check)"]
    VC -->|valid| FF
    VC -->|invalid / unverified| IE
    C -->|operations| OA["operations_agent (8 read + 2 approval tools)"]
    OA -->|read_only tool| OE["operations_execute_tools (ToolExecutionContext + untrusted wrap)"]
    OE --> OA
    OA -->|approval_required tool| VAP["validate_action_proposal"]
    VAP -->|invalid| FF
    VAP -->|valid| PAR["prepare_approval_request (commit DB pending)"]
    PAR --> AHA["await_human_approval (interrupt)"]
    AHA -->|Command resume| VAD["validate_approval_decision"]
    VAD -->|reject / cancel / expire| FAR["format_action_result"]
    VAD -->|approve| RBA["revalidate_business_action (live DB check)"]
    RBA -->|invalid| FAR
    RBA -->|valid| EAA["execute_approved_action (FOR UPDATE + source_approval_id)"]
    EAA --> FAR
    FAR --> FF
    OA -->|done| VO["validate_operations_response (ref resolution + mutation guard)"]
    VO --> FF
    C -->|research| IR["initialize_research (prior report check)"]
    IR --> PR["plan_research (ResearchPlan)"]
    PR --> VRP["validate_research_plan (PII/secret block)"]
    VRP -->|followup| ARF["answer_research_followup (0 searches)"]
    ARF --> FF
    VRP -->|search| ERS["execute_research_searches (Tavily basic <=2 concurrent)"]
    ERS --> NRE["normalize_research_evidence (canonical URL dedup SRC-1..N)"]
    NRE --> AEC["assess_evidence_coverage"]
    AEC -->|continue < max_iter| RSQ["refine_search_queries"]
    RSQ --> ERS
    AEC -->|synthesize| GRR["generate_research_report"]
    GRR --> VRC["validate_research_citations"]
    VRC --> FF
    C -->|unsupported| UI["handle_unavailable_intent"]
```

| Operation | Mode | Rationale |
|---|---|---|
| Auth login, token refresh, RBAC checks | Async FastAPI + async `psycopg` | Low-latency non-blocking DB I/O |
| Health checks, listing conversations/approvals/reports | Async FastAPI | Fast read queries with pagination |
| Document upload validation & metadata save | Async FastAPI | Immediate validation feedback (`202 Accepted`) |
| Document chunking, embedding, FAISS/BM25 indexing | Background task (`BackgroundTasks` / async worker) | Prevents blocking HTTP worker on CPU/embedding I/O |
| LangGraph execution & LiteLLM streaming | Async (`astream_events` / SSE) | Streams progress & final tokens without tying up threads |
| FAISS search & BM25 scoring | Offloaded via `asyncio.to_thread()` | CPU-bound numpy/BM25 work must not block the asyncio event loop |
| Ragas batch evaluation runs | Background task | Long-running multi-sample LLM judge calls |

---

## 4. Recommended Project Folder Structure

Directories below will be created progressively as each phase introduces them (no empty placeholder directories).

```text
ai-company-operations-copilot/
├── .env.example                    # Placeholder-only environment template (Phase 0)
├── .gitignore                      # Excludes .env, venv, node_modules, indexes, logs (Phase 1)
├── CHANGELOG.md                    # Release and phase changelog (Phase 1+)
├── README.md                       # Project overview & setup guide
├── docker-compose.yml              # Local & production container orchestration (Phase 1 / 10)
├── docs/                           # Architecture, planning, security, API, and ADR docs
├── deploy/
│   ├── nginx/                      # Nginx reverse-proxy & TLS config templates (Phase 10)
│   └── aws/                        # EC2 setup, CloudWatch, IAM policy docs/scripts (Phase 10)
├── scripts/                        # Dev/ops scripts (seed admin, run evals, backup FAISS)
├── backend/
│   ├── pyproject.toml              # Pinned backend dependencies & ruff/mypy/pytest config
│   ├── Dockerfile                  # Backend container image
│   ├── alembic.ini                 # Alembic migration configuration
│   ├── alembic/                    # Versioned database migrations
│   ├── app/
│   │   ├── main.py                 # FastAPI app factory, lifespan, router registration
│   │   ├── api/                    # HTTP routes & dependencies (v1/auth, docs, chat, approvals, evals)
│   │   ├── core/                   # Config settings, JWT/Argon2 security, logging, rate limiter, exceptions
│   │   ├── db/                     # SQLAlchemy engine/session setup, base model, checkpointer setup
│   │   ├── models/                 # SQLAlchemy ORM models
│   │   ├── schemas/                # Pydantic request/response/tool schemas
│   │   ├── repositories/           # Focused DB query classes (user, doc, conversation, approval, audit)
│   │   ├── services/               # Business logic (auth, ingestion, approval, research, evaluation)
│   │   ├── retrieval/              # Chunking, embeddings, FAISS store, BM25 store, RRF fusion, reranker
│   │   ├── llm/                    # LiteLLM gateway & AIRuntimeReadinessManager (Phases 3, 8)
│   │   ├── agents/                 # LangGraph state, nodes, edges, research, memory
│   │   ├── tools/                  # Explicit controlled tool registry & Pydantic-validated tools
│   │   ├── security/               # Guardrails, PII/Luhn redaction, rate limits, security audit (Phase 8)
│   │   ├── evaluation/             # Ragas datasets, runner, metric mapping (Phase 9)
│   │   └── observability/          # Langfuse callbacks/helpers & CloudWatch structured logger (Phase 9)
│   └── tests/
│       ├── unit/                   # Pure unit tests (schemas, RRF, tools, graph nodes)
│       ├── integration/            # FastAPI + DB/Redis/migration integration tests
│       └── security/               # AuthZ, isolation, prompt injection, approval bypass tests
└── frontend/
    ├── package.json                # Pinned frontend dependencies & scripts
    ├── Dockerfile                  # Multi-stage Vite build -> Nginx static runtime
    ├── tsconfig.json               # Strict TypeScript compiler config
    ├── vite.config.ts              # Vite + React + Tailwind v4 config
    └── src/
        ├── main.tsx                # App entry & BrowserRouter
        ├── App.tsx                 # Route definitions
        ├── routes/                 # ProtectedRoute & RoleGuard wrappers
        ├── layouts/                # App shell, sidebar, topbar
        ├── pages/                  # Login, Chat, Documents, Approvals, Research, Evaluations, Admin
        ├── components/             # Reusable UI components (citations, approval cards, status badges)
        ├── services/               # Axios instance (interceptors/refresh) & typed API modules
        ├── hooks/                  # Custom hooks (useAuth, useChatStream, useApprovals)
        ├── context/                # AuthContext (in-memory access token & user profile)
        └── types/                  # Shared TypeScript interfaces matching backend schemas
```

---

## 5. Preliminary Database Design

> **Design Rule:** Business and audit entities are modeled in SQLAlchemy + Alembic. **LangGraph internal graph checkpoints** (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) are managed exclusively by `langgraph-checkpoint-postgres` (`AsyncPostgresSaver.setup()`) in PostgreSQL—avoiding duplicate serialization of graph state.

| Proposed Table | Required? | Purpose | Key Fields | Relationships | Key Indexes & Constraints |
|---|---|---|---|---|---|
| `users` | **Yes** | Accounts, roles, active status | `id` (UUID PK), `email`, `hashed_password`, `full_name`, `role` (`admin`/`operator`/`viewer`), `is_active`, `created_at`, `updated_at` | Parent of tokens, conversations, docs, runs, approvals, reports, audits | `UNIQUE(email)`, `CHECK(role IN ...)` |
| `refresh_tokens` | **Yes** | Stateful JWT refresh rotation & revocation | `id` (UUID PK), `user_id` (FK), `token_hash`, `expires_at`, `revoked_at`, `replaced_by_id`, `created_at` | `N:1 -> users.id` (`ON DELETE CASCADE`) | `UNIQUE(token_hash)`, `INDEX(user_id, revoked_at)` |
| `conversations` | **Yes** | Chat threads mapped 1:1 to LangGraph `thread_id` | `id` (UUID PK), `user_id` (FK), `title`, `created_at`, `updated_at` | `N:1 -> users.id`; `1:N -> messages`, `agent_runs` | `INDEX(user_id, updated_at DESC)` |
| `messages` | **Yes** | Clean user/assistant display history & citations (no hidden CoT) | `id` (UUID PK), `conversation_id` (FK), `role` (`user`/`assistant`/`system`), `content`, `citations_json`, `agent_run_id` (FK nullable), `created_at` | `N:1 -> conversations.id` | `INDEX(conversation_id, created_at)` |
| `documents` | **Yes** | Uploaded files, ingestion status, ownership | `id` (UUID PK), `owner_id` (FK), `filename`, `mime_type`, `size_bytes`, `sha256_hash`, `storage_uri`, `visibility` (`private`/`shared`), `status` (`pending`/`indexed`/`failed`), `error_message`, `created_at` | `N:1 -> users.id`; `1:N -> document_chunks_metadata` | `INDEX(owner_id, status)`, `INDEX(sha256_hash)` |
| `document_chunks_metadata` | **Yes** | Chunk text & FAISS/BM25 mapping (enables BM25 rebuild & citation lookup) | `id` (UUID PK), `document_id` (FK), `chunk_index`, `faiss_vector_id` (BIGINT), `content`, `token_count`, `metadata_json`, `created_at` | `N:1 -> documents.id` (`ON DELETE CASCADE`) | `UNIQUE(document_id, chunk_index)`, `INDEX(faiss_vector_id)` |
| `agent_runs` | **Yes** | High-level execution metadata, latency, cost, status, Langfuse trace link | `id` (UUID PK), `conversation_id` (FK), `user_id` (FK), `agent_type` (`knowledge`/`operations`/`research`), `status` (`running`/`awaiting_approval`/`completed`/`failed`), `model_used`, `langfuse_trace_id`, `token_usage_json`, `summary`, `started_at`, `finished_at` | `N:1 -> conversations.id`, `users.id`; `1:N -> tool_executions`, `approval_requests` | `INDEX(user_id, started_at DESC)`, `INDEX(conversation_id)` |
| `tool_executions` | **Yes** | Traceable log of every controlled tool invocation | `id` (UUID PK), `agent_run_id` (FK), `tool_name`, `arguments_json`, `result_summary_json`, `status` (`success`/`denied`/`failed`/`awaiting_approval`), `duration_ms`, `created_at` | `N:1 -> agent_runs.id` | `INDEX(agent_run_id, created_at)`, `INDEX(tool_name, status)` |
| `approval_requests` | **Yes** | Pending/resolved HITL checkpoints for sensitive actions | `id` (UUID PK), `agent_run_id` (FK), `requested_by_user_id` (FK), `tool_name`, `action_payload_json`, `risk_level`, `status` (`pending`/`approved`/`rejected`/`expired`), `expires_at`, `resolved_at`, `created_at` | `N:1 -> agent_runs.id`, `users.id`; `1:N -> approval_events` | `INDEX(status, created_at)`, `INDEX(agent_run_id)` |
| `approval_events` | **Yes** | Immutable audit history of approval decisions (supports multi-step or escalation) | `id` (UUID PK), `approval_request_id` (FK), `actor_user_id` (FK), `decision` (`approved`/`rejected`/`expired`), `comment`, `created_at` | `N:1 -> approval_requests.id`, `users.id` | `INDEX(approval_request_id, created_at)` |
| `research_reports` | **Yes** | Structured Research Agent outputs & sources | `id` (UUID PK), `user_id` (FK), `conversation_id` (FK nullable), `agent_run_id` (FK), `topic`, `status`, `report_markdown`, `sources_json`, `created_at` | `N:1 -> users.id`, `agent_runs.id` | `INDEX(user_id, created_at DESC)` |
| `evaluation_runs` | **Yes** (Phase 9) | Batch Ragas evaluation run summaries | `id` (UUID PK), `triggered_by_user_id` (FK), `dataset_name`, `model_config_json`, `aggregate_scores_json`, `status`, `langfuse_experiment_id`, `created_at`, `finished_at` | `N:1 -> users.id`; `1:N -> evaluation_results` | `INDEX(created_at DESC)` |
| `evaluation_results` | **Yes** (Phase 9) | Per-sample Ragas metric breakdown | `id` (UUID PK), `evaluation_run_id` (FK), `sample_id`, `question`, `scores_json`, `notes`, `created_at` | `N:1 -> evaluation_runs.id` (`ON DELETE CASCADE`) | `INDEX(evaluation_run_id)` |
| `security_events` | **Yes** (Phase 8) | Sanitized security, guardrail, rate-limit, and runtime audit events | `id`, `event_id`, `request_id`, `agent_run_id`, `user_id`, `event_category`, `severity`, `policy_id`, `reason_code`, `action_outcome`, `route_path`, `duration_ms`, `created_at` | `N:1 -> users.id` (`SET NULL`), `agent_runs.id` (`SET NULL`) | `UNIQUE(event_id)`, `INDEX(created_at DESC)`, `INDEX(event_category, created_at DESC)` |

---

## 6. Planned AWS & Production Deployment Architecture

> **Pre-Deployment Confirmation Gate:** No AWS resources have been inspected or provisioned. Before Phase 10 execution, confirm: (1) EC2 instance type & vCPU/RAM budget, (2) EBS volume size & snapshot policy, (3) Security Group rules, (4) DuckDNS update token/DNS pointing to EC2 Elastic IP, and (5) explicit monthly cost approval.

### Target Topology
- **Compute:** Single AWS EC2 Ubuntu LTS instance (recommended baseline: `t3.small` [2 vCPU, 2 GB RAM] for light testing or `t3.medium` [2 vCPU, 4 GB RAM] for comfortable FastAPI + Postgres + Redis + FAISS memory headroom; **never** Kubernetes for this scale).
- **Reverse Proxy & HTTPS:** Host or containerized **Nginx** listening on `80`/`443` with Let's Encrypt TLS certificates for `smartcopilot-ai.duckdns.org`, proxying `/api/*` to FastAPI (`127.0.0.1:8000`) and serving built React static assets.
- **Data Persistence:**
  - PostgreSQL data directory mounted on EBS-backed Docker volume (`pgdata`).
  - FAISS index & BM25 artifacts mounted on EBS-backed Docker volume (`vector_data`).
  - Uploaded raw documents stored on EBS volume (or **optional AWS S3** bucket with lifecycle/encryption if durable off-instance backup is desired).
- **IAM Least Privilege:** EC2 Instance Profile granting only `logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents` (CloudWatch) and, if enabled, scoped `s3:GetObject`/`s3:PutObject` on a single dedicated bucket prefix, plus optional `bedrock:InvokeModel` if Bedrock is enabled.
- **Security Groups:** Inbound `443` (HTTPS) and `80` (ACME HTTP-01 challenge / redirect to HTTPS) from `0.0.0.0/0`; inbound `22` (SSH) restricted strictly to developer IP only. PostgreSQL (`5432`) and Redis (`6379`) remain internal to Docker network—never publicly exposed.

### Rough Cost-Conscious Estimate (Requires Confirmation Before Provisioning)
- `t3.small` (~$15/mo on-demand) to `t3.medium` (~$30/mo on-demand) in `us-east-1` / `ap-south-1`, plus ~30 GB gp3 EBS (~$2.40–$3/mo), Elastic IP (free while attached to running EC2 in standard single-IP setups, verify current AWS IPv4 public IP charge ~$3.60/mo), CloudWatch Logs (<$2–5/mo for low volume), and optional S3 (<$1/mo). **Total estimated infra baseline: ~$22–$40/month** (excluding external LLM API usage; Gemini/Groq free/low-cost tiers keep dev LLM spend minimal).

---

## 7. Unresolved Production-Hardening Backlog (Carried From Phase 2.1 & Phase 3)

Before production multi-user scaling in Phases 8–10, address these explicitly tracked hardening items:

1. **Shared Quota Limiting Across Workers (Phase 2.1):** Ingestion batches currently react to Gemini `429 RetryInfo` locally inside a single worker task. Concurrent workers sharing the same API key need a Redis-backed shared token/RPM rate limiter so multiple ingestion tasks do not simultaneously exhaust provider quotas.
2. **Task-Level Batch Checkpoint Recovery (Phase 2.1):** Within-task retries preserve previously embedded batches, but if a Celery worker restarts mid-document or hits `SoftTimeLimitExceeded`, a fresh task retry re-embeds the document from chunk 0. Persist per-batch embedding progress or checkpoint chunk ranges before production ingestion scaling.
3. **Crash Consistency Between DB & Local Index Files (Phase 2.1):** Atomic `os.replace()` + rollback compensation protect common failures, but a hard `SIGKILL` / power loss between PostgreSQL commit and FAISS/BM25 disk swap still requires calling `POST /api/v1/documents/reindex` (or introducing a two-phase index sync reconciler).
4. **Processing Lease Renewal / Heartbeat (Phase 2.1):** Stale `processing` recovery (`STALE_PROCESSING_TIMEOUT_MINUTES`) reclaims orphaned documents by `updated_at` age; very large documents on slow quotas should periodically renew a lease heartbeat column/key while actively making progress.
5. **Stateless Scope & Phase 6 Preparation:** Phase 3–5 agent runs remain single-turn without `AsyncPostgresSaver` persistence or HITL `interrupt()` approvals (Phase 6), and without Redis per-user request throttling (Phase 8). Phase 5's `ToolExecutionContext`, `RefundEligibilityService`, and `BusinessRepository` are ready for Phase 6 write-approval gating without schema rewrites.
6. **Semantic Faithfulness Evaluation (Phase 4):** Deterministic citation validation proves source provenance against verified retrieved chunks and PostgreSQL ownership, while full semantic claim faithfulness evaluation is deferred to Phase 9 Ragas.
7. **Organization Multi-Tenancy Limitation (Phase 5):** MVP business records enforce per-user `owner_user_id` isolation for employees and explicit platform-wide read oversight for admins; multi-team organization memberships would introduce an `organizations` table later if needed.
