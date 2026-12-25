# Environment Variables Specification

> **Security Rules:**
> - **Never** commit `.env` files to Git.
> - Maintain [`.env.example`](../.env.example) with **placeholder values only**.
> - On AWS EC2, prefer **IAM Instance Profiles** over static `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`.

---

## 1. Provider Requirements Summary

- **Mandatory Infrastructure:** PostgreSQL, Redis, JWT secret, Application URL/CORS settings.
- **Mandatory LLM Provider (at least one for live runs):** **Google Gemini** (`GEMINI_API_KEY`) or **Groq** (`GROQ_API_KEY`) — recommended both for primary + fast fallback in dev.
- **Optional Search Provider (Required for Phase 7 live web research):** **Tavily Search API** (`TAVILY_API_KEY`). If absent or `RESEARCH_ENABLED=false`, General, Knowledge, and Operations workflows still boot and execute cleanly while Research intent degrades safely.
- **Optional LLM Providers:** **Amazon Bedrock** (production AWS option) and **OpenAI** (optional fallback / embedding option).
- **Optional Cloud & Observability:** **Langfuse** (disabled cleanly when `LANGFUSE_ENABLED=false`), **AWS S3** (disabled cleanly when `S3_ENABLED=false`), **AWS CloudWatch** (local stdout JSON when disabled).

---

## 2. Variable Reference

### Core Application & Security
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `APP_NAME` | No | `AI Company Operations Copilot` | Backend | Display name in OpenAPI & logs |
| `APP_ENV` | Yes | `development` | Backend | `development`, `staging`, or `production` |
| `DEBUG` | No | `false` | Backend | Enables verbose local diagnostics (must be `false` in prod) |
| `LOG_LEVEL` | No | `INFO` | Backend | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `BACKEND_CORS_ORIGINS` | Yes | `["http://localhost:5173"]` | Backend | JSON list of allowed frontend origins |
| `JWT_SECRET_KEY` | **Yes** | `CHANGE_ME_GENERATE_A_STRONG_RANDOM_SECRET` | Backend | Signing key for JWT access tokens (min 32 random bytes) |
| `JWT_ALGORITHM` | No | `HS256` | Backend | JWT signing algorithm |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | No | `15` | Backend | Short-lived access token TTL (`ACCESS_TOKEN_EXPIRE_MINUTES` also accepted as alias) |
| `JWT_REFRESH_TOKEN_EXPIRE_DAYS` | No | `7` | Backend | Stateful refresh token TTL in PostgreSQL (`REFRESH_TOKEN_EXPIRE_DAYS` also accepted as alias) |
| `COOKIE_SECURE` | No | `false` (`true` in prod) | Backend | Enforces HTTPS-only auth/CSRF cookies (`COOKIE_SECURE=false` rejected in prod) |
| `ALLOW_PUBLIC_REGISTRATION` | No | `true` (`false` in prod) | Backend | Enables/disables `POST /api/v1/auth/register` (`403 registration_disabled` & UI hidden when `false`) |
| `INITIAL_ADMIN_EMAIL` | CLI only | `admin@example.com` | Backend CLI | Email used by `python -m app.cli.create_admin` |
| `INITIAL_ADMIN_FULL_NAME` | CLI only | `Platform Administrator` | Backend CLI | Display name for initial admin |
| `INITIAL_ADMIN_PASSWORD` | CLI only | `CHANGE_ME_INITIAL_ADMIN_PASSWORD` | Backend CLI | Password for initial admin bootstrap (min 8 chars, letters & digits) |

### Database, Redis & Docker Compose Ports
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `POSTGRES_DB` | Yes (Compose) | `copilot_db` | Compose | PostgreSQL database name |
| `POSTGRES_USER` | Yes (Compose) | `copilot` | Compose | PostgreSQL owner/migration user (`copilot_admin` in `.env.production.example`) |
| `POSTGRES_PASSWORD` | **Yes (Compose)** | `CHANGE_ME_DB_PASSWORD` | Compose | PostgreSQL owner password (required by `docker-compose.yml` & `docker-compose.prod.yml`) |
| `POSTGRES_APP_USER` | Yes (`prod`) | `copilot_app` | Compose (`prod`) | Non-superuser runtime PostgreSQL role (`NOSUPERUSER NOCREATEDB NOCREATEROLE`) |
| `POSTGRES_APP_PASSWORD` | **Yes (`prod`)** | `CHANGE_ME_STRONG_POSTGRES_APP_PASSWORD` | Compose (`prod`) | Password for runtime role `POSTGRES_APP_USER` |
| `REDIS_PASSWORD` | **Yes (`prod`)** | `CHANGE_ME_STRONG_REDIS_PASSWORD` | Compose (`prod`) | Required by `deploy/redis/entrypoint.sh`; must match URL-encoded password in `REDIS_URL` |
| `DATABASE_URL` | **Yes** | `postgresql+psycopg://copilot:CHANGE_ME_DB_PASSWORD@postgres:5432/copilot_db` | Backend / Alembic | PostgreSQL connection URI using `psycopg` v3 |
| `CHECKPOINT_POOL_MIN_SIZE` | No | `1` | Backend | Minimum `AsyncConnectionPool` connections for `AsyncPostgresSaver` (Phase 6 Active) |
| `CHECKPOINT_POOL_MAX_SIZE` | No | `4` | Backend | Maximum `AsyncConnectionPool` connections for `AsyncPostgresSaver` (Phase 6 Active) |
| `REDIS_URL` | **Yes** | `redis://redis:6379/0` | Backend | Redis connection URI |
| `BACKEND_PORT` | No | `8000` | Compose | Localhost host port mapped to backend `:8000` |
| `FRONTEND_PORT` | No | `5173` | Compose | Localhost host port mapped to frontend `:5173` |

### Document Storage, Embeddings & Hybrid Retrieval (Phase 2 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `DATA_DIR` | Yes | `./data` (`/app/data` in Docker) | Backend / Worker | Private directory for uploaded docs, FAISS & BM25 indexes |
| `MAX_UPLOAD_SIZE_MB` | No | `10` | Backend | Max allowed uploaded document size (1–50 MB) |
| `EMBEDDING_PROVIDER` | Yes | `gemini` | Backend / Worker | Active embedding provider (`gemini`) |
| `GEMINI_API_KEY` | Yes (live ingestion/vector search) | `YOUR_GEMINI_API_KEY` | Backend / Worker | Google Gemini API key for `google-genai` |
| `EMBEDDING_MODEL` | Yes | `gemini-embedding-001` | Backend / Worker | Verified Gemini embedding model identifier |
| `EMBEDDING_DIMENSION` | Yes | `768` | Backend / Worker | Output dimensionality (128–3072; recommended 768/1536/3072) |
| `EMBEDDING_BATCH_SIZE` | No | `32` | Worker | Batch size per `embed_content` call (1–100) |
| `EMBEDDING_REQUEST_TIMEOUT_SECONDS` | No | `30` | Backend / Worker | Timeout per Gemini embedding request |
| `EMBEDDING_MAX_RETRIES` | No | `4` | Backend / Worker | Max retry attempts per batch for transient/rate-limit errors |
| `EMBEDDING_RATE_LIMIT_MAX_WAIT_SECONDS` | No | `65` | Backend / Worker | Max backoff wait honoring Gemini `429` `retryDelay` |
| `STALE_PROCESSING_TIMEOUT_MINUTES` | No | `15` | Backend / Worker | Age threshold after which stuck `processing` documents can be reclaimed |
| `CHUNK_SIZE_CHARS` | No | `1200` | Worker | Target character size per chunk |
| `CHUNK_OVERLAP_CHARS` | No | `200` | Worker | Overlap characters between adjacent chunks |
| `RETRIEVAL_DEFAULT_TOP_K` | No | `5` | Backend | Default retrieval result count |
| `RETRIEVAL_MAX_TOP_K` | No | `20` | Backend | Maximum allowed `top_k` per search request |
| `RRF_K` | No | `60` | Backend | Reciprocal Rank Fusion smoothing constant |
| `FAISS_NUM_THREADS` | No | `1` | Backend / Worker | OpenMP/BLAS/MKL/NumExpr/FAISS thread cap to prevent thread oversubscription |
| `RETRIEVAL_INDEX_CACHE_MAX_ENTRIES` | No | `16` | Backend | Bounded LRU in-process cache entries for per-user FAISS/BM25 indexes (`0` disables caching) |

### Resource Management & Worker Tuning (Phase 3.2 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `DB_POOL_SIZE` | No | `5` | Backend | Async SQLAlchemy persistent connection pool size |
| `DB_MAX_OVERFLOW` | No | `5` | Backend | Async SQLAlchemy max temporary overflow connections |
| `WORKER_DB_POOL_SIZE` | No | `2` | Worker | Sync SQLAlchemy pool size inside Celery worker |
| `WORKER_DB_MAX_OVERFLOW` | No | `2` | Worker | Sync SQLAlchemy overflow connections inside Celery worker |
| `CELERY_WORKER_CONCURRENCY` | No | `1` | Worker | Celery worker concurrency (`docker-compose.yml` `--concurrency`) |
| `CELERY_WORKER_PREFETCH_MULTIPLIER` | No | `1` | Worker | Tasks prefetched per worker process (`1` avoids head-of-line blocking) |
| `CELERY_WORKER_MAX_TASKS_PER_CHILD` | No | `25` | Worker | Recycles worker child processes cleanly to bound long-run memory growth |
| `LLM_PREWARM_ON_STARTUP` | No | `true` | Backend | Non-blocking background pre-import of LiteLLM (`skipped` in `app_env=test`) |
| `AGENT_MAX_CONCURRENT_RUNS` | No | `4` | Backend | Per-process asyncio semaphore ceiling for concurrent agent executions |
| `REDIS_MAXMEMORY` | No | `192mb` | Redis | Hard Redis memory ceiling (`--maxmemory-policy noeviction` protects Celery/auth keys) |

### LLM Gateway (LiteLLM — Phase 3 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `GEMINI_API_KEY` | Yes (for Gemini primary) | `YOUR_GEMINI_API_KEY` | Backend / Worker | Google Gemini API key (shared by Phase 2 embeddings & Phase 3 chat) |
| `GROQ_API_KEY` | Optional (recommended fallback) | `YOUR_GROQ_API_KEY` | Backend | Groq API key for fast Phase 3 fallback inference |
| `OPENAI_API_KEY` | Optional | `` | Backend | Optional OpenAI key if an `openai/...` model is configured |
| `LLM_PRIMARY_MODEL` | No | `gemini/gemini-3.5-flash-lite` | Backend | Primary LiteLLM model ID (`LITELLM_PRIMARY_MODEL` also accepted as alias) |
| `LLM_FALLBACK_MODEL` | No | `groq/openai/gpt-oss-20b` | Backend | Fallback LiteLLM model ID supporting tools & JSON schemas (`LITELLM_FALLBACK_MODEL` also accepted as alias) |
| `LLM_TEMPERATURE` | No | `0.2` | Backend | Deterministic chat temperature (`0.0–1.0`, omitted automatically if model excludes it) |
| `LLM_MAX_OUTPUT_TOKENS` | No | `1024` | Backend | Maximum output tokens per chat completion |
| `LLM_REQUEST_TIMEOUT_SECONDS` | No | `15` | Backend | Per-attempt timeout cap for LiteLLM calls (bounded by remaining workflow `deadline_monotonic`) |
| `LLM_MAX_RETRIES` | No | `1` | Backend | Bounded transient retries owned exclusively by `LiteLLMGateway` (skipped on timeout when fallback is active) |
| `LLM_FALLBACK_ENABLED` | No | `true` | Backend | Enables controlled fallback to `LLM_FALLBACK_MODEL` on eligible failures |
| `LITELLM_EVAL_MODEL` | Planned (Phase 9) | `gemini/gemini-3.5-flash-lite` | Backend | Judge model used by Ragas evaluation runs |

### Knowledge Assistant (Phase 4 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `KNOWLEDGE_RETRIEVAL_TOP_K` | No | `5` | Backend | Maximum chunks requested from hybrid retrieval per Knowledge query (`1–20`) |
| `KNOWLEDGE_MAX_CONTEXT_CHARS` | No | `16000` | Backend | Character budget for packed evidence context sent to `LiteLLMGateway` |
| `KNOWLEDGE_MAX_QUERY_REWRITES` | No | `1` | Backend | Upper bound on optional bounded query rewrites (`0–2`) |
| `KNOWLEDGE_MAX_ANSWER_TOKENS` | No | `1024` | Backend | Output token ceiling for `generate_grounded_answer` (`128–4096`) |
| `KNOWLEDGE_RETRIEVAL_MODE` | No | `hybrid` | Backend | Retrieval strategy for Knowledge Assistant (`hybrid`, `vector`, or `keyword`) |

### Agent Limits, Memory & HITL Approvals (Phases 3–6 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `AGENT_MAX_STEPS` | No | `14` | Backend | Maximum workflow step counter (`recursion_limit` derived from `2 * max + 4`) |
| `AGENT_MAX_TOOL_CALLS` | No | `6` | Backend | Maximum controlled tool executions per single workflow run |
| `AGENT_MAX_TOOL_RESULT_CHARS` | No | `8000` | Backend | Maximum serialized JSON character size per controlled tool result |
| `AGENT_MAX_EXECUTION_SECONDS` | No | `60` | Backend | Default LangGraph workflow timeout ceiling (General/Knowledge/Operations) |
| `AGENT_MAX_INPUT_CHARS` | No | `4000` | Backend | Maximum user input character length enforced before LLM calls |
| `BUSINESS_REFUND_WINDOW_DAYS` | No | `30` | Backend | Configurable demonstration return window (days) for `check_refund_eligibility` |
| `CONVERSATION_MAX_CONTEXT_MESSAGES` | No | `12` | Backend | Maximum message window passed to LLM turns (Phase 6 Active) |
| `CONVERSATION_MAX_CONTEXT_CHARS` | No | `24000` | Backend | Maximum character budget for multi-turn conversation history (Phase 6 Active) |
| `CONVERSATION_MAX_MESSAGE_CHARS` | No | `4000` | Backend | Maximum persisted single-turn message length bound (Phase 6 Active) |
| `APPROVAL_EXPIRATION_HOURS` | No | `24` | Backend | Hours before pending HITL approval requests expire automatically (Phase 6 Active) |

### Security Guardrails, Rate Limiting & Runtime Reliability (Phase 8 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `MAX_REQUEST_BODY_BYTES` | No | `1048576` | Backend | Max non-upload JSON payload ceiling returning `413 payload_too_large` |
| `GUARDRAILS_BLOCK_PROMPT_INJECTION` | No | `true` | Backend | Blocks direct prompt injection after NFKC/zero-width normalization |
| `GUARDRAILS_BLOCK_INPUT_SECRETS` | No | `true` | Backend | Blocks raw API keys, JWTs, PEM keys, and DB URIs in user messages |
| `GUARDRAILS_MINIMIZE_EXTERNAL_LLM_CONTEXT` | No | `true` | Backend | Redacts unnecessary secrets/PII before sending context to external LLMs |
| `ENABLE_PII_REDACTION` | No | `true` | Backend | Controls PII detection/redaction during external LLM minimization |
| `GUARDRAILS_REDACT_OUTPUT_PII` | No | `false` | Backend | Optional output PII redaction (secrets/tracebacks/unsafe links always redacted) |
| `RATE_LIMIT_ENABLED` | No | `true` | Backend | Enables atomic fixed-window Redis rate limiting |
| `RATE_LIMIT_FAIL_CLOSED` | No | `true` | Backend | Returns `503 security_control_unavailable` when Redis limiter fails |
| `RATE_LIMIT_WINDOW_SECONDS` | No | `60` | Backend | Rate-limit fixed window duration in seconds |
| `RATE_LIMIT_LOGIN_PER_WINDOW` | No | `20` | Backend | Per-IP login attempts per window |
| `RATE_LIMIT_REGISTER_PER_WINDOW` | No | `15` | Backend | Per-IP registration attempts per window |
| `RATE_LIMIT_REFRESH_PER_WINDOW` | No | `30` | Backend | Per-IP session refresh attempts per window |
| `RATE_LIMIT_AGENT_PER_WINDOW` | No | `30` | Backend | Per-user agent execution requests per window |
| `RATE_LIMIT_RESEARCH_PER_WINDOW` | No | `15` | Backend | Per-user research-intent dispatches per window |
| `RATE_LIMIT_UPLOAD_PER_WINDOW` | No | `20` | Backend | Per-user document uploads per window |
| `RATE_LIMIT_APPROVAL_PER_WINDOW` | No | `30` | Backend | Per-user approval actions per window |
| `RESEARCH_USER_MAX_SEARCHES_PER_HOUR` | No | `40` | Backend | Per-user hourly Tavily search attempt cap |
| `RESEARCH_GLOBAL_DAILY_SEARCH_BUDGET` | No | `250` | Backend | Application-wide daily Tavily search budget cap |
| `RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET` | No | `1000` | Backend | Application-wide UTC monthly Tavily credit budget (`basic=1`, `advanced=2`, Phase 9 Stage 5) |
| `TRUST_PROXY_HEADERS` | No | `false` | Backend | Enables `X-Forwarded-For` parsing strictly from `TRUSTED_PROXY_IPS` |
| `TRUSTED_PROXY_IPS` | No | `["127.0.0.1", "::1"]` | Backend | Reverse-proxy IPs/CIDRs permitted to supply forwarded client IPs |
| `CHECKPOINT_ACQUIRE_TIMEOUT_SECONDS` | No | `10.0` | Backend | Bounded `AsyncConnectionPool` connection acquisition timeout |
| `REDIS_OPERATION_TIMEOUT_SECONDS` | No | `3.0` | Backend | Timeout for Redis lock ownership checks, atomic renewals, and rate-limiter operations |
| `AI_READINESS_WAIT_SECONDS` | No | `2.0` | Backend | Brief wait on `/agents/run` while startup prewarm is initializing |

### Multi-Step Research Agent & Tavily Web Search (Phase 7 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `TAVILY_API_KEY` | For live web research | `YOUR_TAVILY_API_KEY` | Backend | Secret Tavily API key sent only via `Authorization: Bearer` to `https://api.tavily.com/search` |
| `RESEARCH_ENABLED` | No | `true` | Backend | Enables/disables Phase 7 Research routing |
| `RESEARCH_SEARCH_DEPTH` | No | `basic` | Backend | Strictly locked to `basic` (`1` credit/call cost guardrail; no `advanced` depth) |
| `RESEARCH_MAX_SEARCH_CALLS` | No | `4` | Backend | Maximum outbound Tavily search requests per single workflow run |
| `RESEARCH_MAX_ITERATIONS` | No | `2` | Backend | Maximum research search iterations (initial + 1 refinement iteration) |
| `RESEARCH_MAX_QUERIES_PER_ITERATION` | No | `2` | Backend | Maximum search queries dispatched per research iteration |
| `RESEARCH_MAX_RESULTS_PER_SEARCH` | No | `5` | Backend | Maximum results requested per Tavily call |
| `RESEARCH_MAX_CONCURRENT_SEARCHES` | No | `2` | Backend | Per-run concurrent Tavily HTTP search ceiling |
| `RESEARCH_GLOBAL_MAX_CONCURRENT_SEARCHES` | No | `4` | Backend | Global process-wide asyncio semaphore cap for concurrent Tavily searches |
| `RESEARCH_SEARCH_TIMEOUT_SECONDS` | No | `8` | Backend | Per-search connection/read timeout (`2–30s`) bounded by remaining workflow deadline |
| `RESEARCH_MAX_SEARCH_RETRIES` | No | `1` | Backend | Bounded transient retries (`429`/`5xx`/timeout) consuming per-run call budget |
| `RESEARCH_MAX_SOURCES` | No | `12` | Backend | Maximum deduplicated normalized sources retained per report |
| `RESEARCH_MAX_SOURCE_CONTENT_CHARS` | No | `2000` | Backend | Maximum cleaned character excerpt stored per source |
| `RESEARCH_MAX_CONTEXT_CHARS` | No | `24000` | Backend | Packed external evidence character ceiling sent to synthesis prompts |
| `RESEARCH_MAX_REPORT_TOKENS` | No | `4096` | Backend | Output token ceiling (`500–8192`) ensuring reasoning + full JSON report fit without `json_validate_failed` truncation |
| `RESEARCH_MAX_EXECUTION_SECONDS` | No | `120` | Backend | End-to-end budget ceiling (`15–300s`) accommodating multi-step planning, 2 Tavily iterations, coverage check, and synthesis |

### Observability, Evaluation & Optional AWS Integration (Phase 9 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `OBSERVABILITY_ENABLED` | No | `true` | Backend | Enables structured monotonic trace/span emission |
| `TELEMETRY_PERSISTENCE_ENABLED` | No | `false` (`true` after `0009`) | Backend | Enables non-blocking PostgreSQL `llm_usage_events` sink (`PostgresTelemetrySink`) |
| `TELEMETRY_MAX_QUEUE_SIZE` | No | `1000` | Backend | Bounded in-memory telemetry buffer capacity |
| `TELEMETRY_FLUSH_INTERVAL_SECONDS` | No | `1.0` | Backend | Periodic telemetry batch flush interval |
| `TELEMETRY_FLUSH_BATCH_SIZE` | No | `100` | Backend | Max telemetry events flushed per batch transaction |
| `EVAL_MAX_CONCURRENT_RUNS` | No | `2` | Backend | Max concurrent offline evaluation runs per backend process |
| `EVAL_EXECUTION_TIMEOUT_SECONDS` | No | `60.0` | Backend | Bounded execution timeout per offline evaluation run |
| `EVAL_LEASE_SECONDS` | No | `30` | Backend | PostgreSQL execution lease TTL for evaluation workers |
| `EVAL_HEARTBEAT_INTERVAL_SECONDS` | No | `10.0` | Backend | Lease heartbeat renewal interval while evaluation executes |
| `EVAL_LLM_JUDGE_ENABLED` | No | `false` | Backend | Enables optional Ragas LLM-as-a-judge evaluation (disabled offline by default) |
| `RATE_LIMIT_EVAL_PER_WINDOW` | No | `30` | Backend | Admin evaluation endpoint rate-limit ceiling per window |
| `LANGFUSE_ENABLED` | No | `false` | Backend | Toggles optional Langfuse v2 trace/generation export |
| `LANGFUSE_INCLUDE_TEXT_PAYLOADS` | No | `false` | Backend | Opt-in for prompt/output text export (never enable with sensitive data) |
| `LANGFUSE_SAMPLE_RATE` | No | `1.0` | Backend | Sampling ratio (`0.0–1.0`) when Langfuse is enabled |
| `LANGFUSE_TIMEOUT_SECONDS` | No | `3.0` | Backend | Bounded HTTP export timeout for Langfuse adapter |
| `LANGFUSE_MAX_QUEUE_SIZE` | No | `256` | Backend | Bounded local queue before dropping excess Langfuse events |
| `LANGFUSE_PUBLIC_KEY` | If enabled | `` | Backend | Langfuse project public key |
| `LANGFUSE_SECRET_KEY` | If enabled | `` | Backend | Langfuse project secret key |
| `LANGFUSE_HOST` | No | `https://cloud.langfuse.com` | Backend | Langfuse host URL |
| `AWS_REGION` | Optional | `us-east-1` | Backend / Infra | Region for optional Bedrock, S3, CloudWatch |
| `AWS_BEDROCK_ENABLED` | No | `false` | Backend | Enables Bedrock models in LiteLLM router |
| `S3_ENABLED` | No | `false` | Backend | Enables optional S3 backup/storage sync |
| `S3_BUCKET_NAME` | If enabled | `` | Backend | Target S3 bucket for backups/uploads |
| `CLOUDWATCH_ENABLED` | No | `false` | Backend | Enables CloudWatch log shipping metadata |
| `CLOUDWATCH_LOG_GROUP` | If enabled | `/ai-company-operations-copilot/backend` | Backend / Infra | Target CloudWatch log group |

### Frontend Public Variables (`VITE_*`)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `VITE_API_BASE_URL` | **Yes** | `http://localhost:8000/api/v1` | Frontend | Public API base URL (prod: `https://smartcopilot-ai.duckdns.org/api/v1`) |
| `VITE_APP_TITLE` | No | `AI Company Operations Copilot` | Frontend | UI title; **never** put secrets in `VITE_*` variables |
