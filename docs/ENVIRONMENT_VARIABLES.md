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
| `JWT_SECRET_KEY` | **Yes** | `CHANGE_ME_USE_32_PLUS_BYTE_RANDOM_SECRET` | Backend | Signing key for JWT access tokens (min 32 random bytes) |
| `JWT_ALGORITHM` | No | `HS256` | Backend | JWT signing algorithm |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | No | `15` | Backend | Short-lived access token TTL |
| `REFRESH_TOKEN_EXPIRE_DAYS` | No | `7` | Backend | Stateful refresh token TTL in PostgreSQL |

### Database & Redis
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `DATABASE_URL` | **Yes** | `postgresql+psycopg://copilot:CHANGE_ME@localhost:5432/copilot_db` | Backend / Alembic | PostgreSQL connection URI using `psycopg` v3 |
| `LANGGRAPH_CHECKPOINT_DB_URI` | No | *(falls back to normalized `DATABASE_URL`)* | Backend | Standard `postgresql://...` libpq URI for `AsyncPostgresSaver` |
| `REDIS_URL` | **Yes** | `redis://localhost:6379/0` | Backend | Redis connection URI for rate limiting & cache |

### LLM Gateway & Embeddings (LiteLLM)
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `GEMINI_API_KEY` | Recommended | `YOUR_GEMINI_API_KEY` | Backend | Google Gemini API key (primary dev/prod LLM & embeddings) |
| `GROQ_API_KEY` | Recommended | `YOUR_GROQ_API_KEY` | Backend | Groq API key (fast inference & fallback provider) |
| `OPENAI_API_KEY` | Optional | `` | Backend | Optional OpenAI fallback/evaluation key |
| `LITELLM_PRIMARY_MODEL` | Yes | `gemini/gemini-2.5-flash` | Backend | Default chat/orchestration model via LiteLLM |
| `LITELLM_FALLBACK_MODEL` | No | `groq/llama-3.3-70b-versatile` | Backend | Fallback model on rate limit or transient outage |
| `LITELLM_EVAL_MODEL` | No | `gemini/gemini-2.5-flash` | Backend | Judge model used by Ragas evaluation runs |
| `EMBEDDING_MODEL` | Yes | `gemini/text-embedding-004` | Backend | Embedding model for FAISS indexing & queries |
| `LLM_REQUEST_TIMEOUT_SECONDS` | No | `45` | Backend | Per-request timeout for LiteLLM calls |

### Document Storage & Retrieval
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `DATA_DIR` | Yes | `./data` | Backend | Base local directory for uploads & indexes |
| `FAISS_INDEX_PATH` | Yes | `./data/faiss` | Backend | Persistent path for FAISS index files |
| `BM25_INDEX_PATH` | Yes | `./data/bm25` | Backend | Persistent path for serialized BM25 index |
| `MAX_UPLOAD_SIZE_MB` | No | `10` | Backend | Max allowed uploaded document size |

### Agent Limits & Guardrails
| Variable | Required | Default / Placeholder | Scope | Description |
|---|---|---|---|---|
| `AGENT_MAX_STEPS` | No | `12` | Backend | LangGraph `recursion_limit` ceiling |
| `APPROVAL_EXPIRY_MINUTES` | No | `60` | Backend | TTL before pending HITL approval requests expire |
| `RATE_LIMIT_PER_MINUTE` | No | `60` | Backend | Default per-user API request rate limit |
| `ENABLE_PII_REDACTION` | No | `true` | Backend | Masks detected PII in prompts/logs (Phase 8) |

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
