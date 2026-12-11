# Environment Variables Specification

> **Security Rules:**
> - **Never** commit `.env` files to Git.
> - Maintain [`.env.example`](../.env.example) with **placeholder values only**.
> - On AWS EC2, prefer **IAM Instance Profiles** over static `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`.

---

## 1. Provider Requirements Summary

- **Mandatory Infrastructure:** PostgreSQL, Redis, JWT secret, Application URL/CORS settings.
- **Mandatory LLM Provider (at least one for live runs):** **Google Gemini** (`GEMINI_API_KEY`) or **Groq** (`GROQ_API_KEY`) — recommended both for primary + fast fallback in dev.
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
| `COOKIE_SECURE` | No | `false` (`true` in prod) | Backend | Enforces HTTPS-only auth/CSRF cookies |
| `INITIAL_ADMIN_EMAIL` | CLI only | `admin@example.com` | Backend CLI | Email used by `python -m app.cli.create_admin` |
| `INITIAL_ADMIN_FULL_NAME` | CLI only | `Platform Administrator` | Backend CLI | Display name for initial admin |
| `INITIAL_ADMIN_PASSWORD` | CLI only | `CHANGE_ME_INITIAL_ADMIN_PASSWORD` | Backend CLI | Password for initial admin bootstrap (min 8 chars, letters & digits) |

### Database, Redis & Docker Compose Ports
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `POSTGRES_DB` | Yes (Compose) | `copilot_db` | Compose | PostgreSQL database name |
| `POSTGRES_USER` | Yes (Compose) | `copilot` | Compose | PostgreSQL user |
| `POSTGRES_PASSWORD` | **Yes (Compose)** | `CHANGE_ME_DB_PASSWORD` | Compose | PostgreSQL password (required by `docker-compose.yml`) |
| `DATABASE_URL` | **Yes** | `postgresql+psycopg://copilot:CHANGE_ME_DB_PASSWORD@postgres:5432/copilot_db` | Backend / Alembic | PostgreSQL connection URI using `psycopg` v3 |
| `LANGGRAPH_CHECKPOINT_DB_URI` | No | *(Planned Phase 6)* | Backend | Standard `postgresql://...` libpq URI for `AsyncPostgresSaver` |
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

### LLM Gateway (LiteLLM — Phase 3 Active)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `GEMINI_API_KEY` | Yes (for Gemini primary) | `YOUR_GEMINI_API_KEY` | Backend / Worker | Google Gemini API key (shared by Phase 2 embeddings & Phase 3 chat) |
| `GROQ_API_KEY` | Optional (recommended fallback) | `YOUR_GROQ_API_KEY` | Backend | Groq API key for fast Phase 3 fallback inference |
| `OPENAI_API_KEY` | Optional | `` | Backend | Optional OpenAI key if an `openai/...` model is configured |
| `LLM_PRIMARY_MODEL` | No | `gemini/gemini-3.5-flash-lite` | Backend | Primary LiteLLM model ID (`LITELLM_PRIMARY_MODEL` also accepted as alias) |
| `LLM_FALLBACK_MODEL` | No | `groq/openai/gpt-oss-20b` | Backend | Fallback LiteLLM model ID supporting tools & JSON schemas (`LITELLM_FALLBACK_MODEL` also accepted as alias) |
| `LLM_TEMPERATURE` | No | `0.2` | Backend | Deterministic chat temperature (`0.0–1.0`) |
| `LLM_MAX_OUTPUT_TOKENS` | No | `1024` | Backend | Maximum output tokens per chat completion |
| `LLM_REQUEST_TIMEOUT_SECONDS` | No | `30` | Backend | Per-request timeout for LiteLLM calls |
| `LLM_MAX_RETRIES` | No | `2` | Backend | Bounded transient retries owned exclusively by `LiteLLMGateway` |
| `LLM_FALLBACK_ENABLED` | No | `true` | Backend | Enables controlled fallback to `LLM_FALLBACK_MODEL` on eligible failures |
| `LITELLM_EVAL_MODEL` | Planned (Phase 9) | `gemini/gemini-3.5-flash-lite` | Backend | Judge model used by Ragas evaluation runs |

### Agent Limits & Guardrails (Phase 3 Active / Phase 6–8 Planned)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `AGENT_MAX_STEPS` | No | `10` | Backend | Maximum workflow step counter (`recursion_limit` derived from `2 * max + 2`) |
| `AGENT_MAX_TOOL_CALLS` | No | `4` | Backend | Maximum controlled tool executions per single workflow run |
| `AGENT_MAX_EXECUTION_SECONDS` | No | `45` | Backend | End-to-end LangGraph workflow timeout ceiling |
| `AGENT_MAX_INPUT_CHARS` | No | `4000` | Backend | Maximum user input character length enforced before LLM calls |
| `APPROVAL_EXPIRY_MINUTES` | Planned (Phase 6) | `60` | Backend | TTL before pending HITL approval requests expire |
| `RATE_LIMIT_PER_MINUTE` | Planned (Phase 8) | `60` | Backend | Default per-user API request rate limit |
| `ENABLE_PII_REDACTION` | Planned (Phase 8) | `true` | Backend | Masks detected PII in prompts/logs |

### Observability & Optional AWS Integration
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `LANGFUSE_ENABLED` | No | `false` | Backend | Toggles Langfuse tracing & score upload |
| `LANGFUSE_PUBLIC_KEY` | If enabled | `YOUR_LANGFUSE_PUBLIC_KEY` | Backend | Langfuse project public key |
| `LANGFUSE_SECRET_KEY` | If enabled | `YOUR_LANGFUSE_SECRET_KEY` | Backend | Langfuse project secret key |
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
