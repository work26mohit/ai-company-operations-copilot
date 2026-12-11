# Database Schema & Migrations

> **Status:** Phase 1 (`users`, `refresh_tokens`), Phase 2 (`documents`, `document_chunks`, `document_chunks_faiss_id_seq`), and Phase 3 (`agent_runs`, `tool_executions`) implemented via Alembic revisions `0001_initial_auth`, `0002_documents_and_chunks`, and `0003_agent_telemetry`. Future-phase tables remain **Planned**.

---

## 1. Engine & Driver Architecture

- **DBMS:** PostgreSQL 16 (`postgres:16-alpine` in Docker Compose)
- **Driver:** `psycopg[binary,pool]==3.3.10` (Psycopg 3) used consistently for SQLAlchemy async web requests, synchronous Alembic migrations, and synchronous Celery ingestion worker sessions.
- **Naming Conventions:** All constraints and indexes follow `Base.metadata` conventions (`pk_`, `fk_`, `uq_`, `ix_`, `ck_`).

---

## 2. Implemented Tables

### `users` (Phase 1)
| Column | Type | Nullable | Constraints / Indexes | Notes |
|---|---|---|---|---|
| `id` | `UUID` | No | `PRIMARY KEY` (`pk_users`) | Generated via `uuid.uuid4` |
| `email` | `VARCHAR(255)` | No | `UNIQUE`, `INDEX` (`ix_users_email`) | Normalized lowercase |
| `full_name` | `VARCHAR(120)` | No | — | Display name |
| `hashed_password` | `VARCHAR(255)` | No | — | Argon2id hash (`pwdlib`) |
| `role` | `VARCHAR(32)` | No | `CHECK (role IN ('admin', 'employee'))` | Default: `'employee'` |
| `is_active` | `BOOLEAN` | No | Default `true` | Inactive users rejected |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | No | `DEFAULT now()` | UTC timestamps |

### `refresh_tokens` (Phase 1)
| Column | Type | Nullable | Constraints / Indexes | Notes |
|---|---|---|---|---|
| `id` | `UUID` | No | `PRIMARY KEY` | Token record ID |
| `user_id` | `UUID` | No | `FK -> users.id ON DELETE CASCADE`, `INDEX` | Owning user |
| `token_hash` | `VARCHAR(64)` | No | `UNIQUE`, `INDEX` | SHA-256 digest of opaque token |
| `expires_at` | `TIMESTAMPTZ` | No | — | Expiration time |
| `revoked_at` | `TIMESTAMPTZ` | Yes | `INDEX (user_id, revoked_at)` | Rotation / logout / reuse revocation |
| `created_at` | `TIMESTAMPTZ` | No | `DEFAULT now()` | Issuance time |

### `documents` (Phase 2)
Authoritative metadata store for user-owned knowledge documents.

| Column | Type | Nullable | Constraints / Indexes | Notes |
|---|---|---|---|---|
| `id` | `UUID` | No | `PRIMARY KEY` | Document UUID |
| `owner_user_id` | `UUID` | No | `FK -> users.id ON DELETE CASCADE`, `INDEX` | Strict user ownership |
| `original_filename` | `VARCHAR(255)` | No | — | Raw basename |
| `sanitized_filename` | `VARCHAR(255)` | No | — | Safe sanitized display filename |
| `file_type` | `VARCHAR(16)` | No | `CHECK (file_type IN ('pdf', 'docx', 'csv', 'txt'))` | Validated extension/signature |
| `mime_type` | `VARCHAR(128)` | No | — | Canonical MIME type |
| `file_size` | `BIGINT` | No | — | File size in bytes |
| `sha256_checksum` | `VARCHAR(64)` | No | `INDEX`, `UNIQUE (owner_user_id, sha256_checksum)` | Duplicate detection per user |
| `storage_key` | `VARCHAR(512)` | No | `UNIQUE` | UUID-based storage key (`users/<uid>/<doc_id>.<ext>`) |
| `processing_status` | `VARCHAR(32)` | No | `CHECK (IN uploaded/queued/processing/completed/failed)`, `INDEX (owner_user_id, processing_status)` | Lifecycle status |
| `processing_error` | `TEXT` | Yes | — | Safe sanitized error message |
| `chunk_count` | `INTEGER` | No | Default `0` | Total indexed chunks |
| `embedding_provider` | `VARCHAR(64)` | Yes | — | e.g., `gemini` |
| `embedding_model` | `VARCHAR(128)` | Yes | — | e.g., `gemini-embedding-001` |
| `embedding_dimension` | `INTEGER` | Yes | — | e.g., `768` |
| `created_at` / `updated_at` | `TIMESTAMPTZ` | No | `INDEX (owner_user_id, created_at)` | Lifecycle timestamps |
| `processed_at` | `TIMESTAMPTZ` | Yes | — | Last successful completion timestamp |

### `document_chunks` (Phase 2)
PostgreSQL remains the authoritative source of truth for chunk text and FAISS vector ID mappings.

| Column | Type | Nullable | Constraints / Indexes | Notes |
|---|---|---|---|---|
| `id` | `UUID` | No | `PRIMARY KEY` | Chunk UUID |
| `document_id` | `UUID` | No | `FK -> documents.id ON DELETE CASCADE`, `INDEX` | Parent document |
| `owner_user_id` | `UUID` | No | `FK -> users.id ON DELETE CASCADE`, `INDEX (owner_user_id, document_id)` | Owner filter |
| `chunk_index` | `INTEGER` | No | `UNIQUE (document_id, chunk_index)` | Sequential order |
| `faiss_vector_id` | `BIGINT` | No | `UNIQUE`, `nextval('document_chunks_faiss_id_seq')` | Stable 64-bit ID for FAISS `IndexIDMap2` |
| `chunk_text` | `TEXT` | No | — | Normalized chunk content |
| `page_number` | `INTEGER` | Yes | — | Source PDF page (1-indexed) |
| `section_title` | `VARCHAR(255)` | Yes | — | DOCX heading or CSV row range |
| `token_count` | `INTEGER` | No | — | Estimated token count |
| `metadata_json` | `JSONB` | No | Default `{}` | Additional structured segment metadata |
| `created_at` | `TIMESTAMPTZ` | No | — | Creation timestamp |

### `agent_runs` (Phase 3)
Records non-sensitive LangGraph workflow execution telemetry without storing raw sensitive prompts, tool payloads, or hidden chain-of-thought.

| Column | Type | Nullable | Constraints / Indexes | Notes |
|---|---|---|---|---|
| `id` | `UUID` | No | `PRIMARY KEY` | Run UUID |
| `owner_user_id` | `UUID` | No | `FK -> users.id ON DELETE CASCADE`, `INDEX (owner_user_id, created_at)`, `INDEX (owner_user_id, execution_status)` | Strict user isolation |
| `request_id` | `VARCHAR(64)` | Yes | `INDEX` | Correlation ID from `X-Request-ID` |
| `workflow_name` | `VARCHAR(64)` | No | — | e.g., `copilot_foundation` |
| `detected_intent` | `VARCHAR(32)` | Yes | — | `general`, `knowledge`, `operations`, `research`, `unsupported` |
| `execution_status` | `VARCHAR(32)` | No | `CHECK (IN running/completed/failed/timed_out/rejected)` | Workflow status |
| `requested_model` | `VARCHAR(128)` | No | — | Configured primary LiteLLM model ID |
| `actual_provider` | `VARCHAR(64)` | Yes | — | Provider that served final output (`gemini`, `groq`, etc.) |
| `actual_model` | `VARCHAR(128)` | Yes | — | Actual model ID used (reflects fallback if triggered) |
| `fallback_used` | `BOOLEAN` | No | Default `false` | Whether provider fallback occurred |
| `input_tokens` | `INTEGER` | Yes | — | Aggregated prompt tokens across graph steps |
| `output_tokens` | `INTEGER` | Yes | — | Aggregated completion tokens across graph steps |
| `total_tokens` | `INTEGER` | Yes | — | Total token count |
| `duration_ms` | `INTEGER` | Yes | — | End-to-end execution duration (ms) |
| `safe_error_category` | `VARCHAR(64)` | Yes | — | Sanitized non-sensitive error classification |
| `created_at` | `TIMESTAMPTZ` | No | `DEFAULT now()` | Start timestamp |
| `completed_at` | `TIMESTAMPTZ` | Yes | — | Finish timestamp |

### `tool_executions` (Phase 3)
Audit telemetry for every controlled tool invocation within an `agent_runs` workflow.

| Column | Type | Nullable | Constraints / Indexes | Notes |
|---|---|---|---|---|
| `id` | `UUID` | No | `PRIMARY KEY` | Execution record UUID |
| `agent_run_id` | `UUID` | No | `FK -> agent_runs.id ON DELETE CASCADE`, `INDEX (agent_run_id, created_at)` | Parent workflow run |
| `tool_name` | `VARCHAR(64)` | No | — | Registered tool name or rejected unknown name |
| `execution_status` | `VARCHAR(32)` | No | `CHECK (IN completed/denied/failed/timed_out)` | Outcome status |
| `duration_ms` | `INTEGER` | No | Default `0` | Tool runtime (ms) |
| `safe_error_category` | `VARCHAR(64)` | Yes | — | e.g., `unknown_tool`, `permission_denied`, `invalid_tool_arguments`, `tool_timeout` |
| `created_at` | `TIMESTAMPTZ` | No | `DEFAULT now()` | Timestamp |

---

## 3. Migration History

| Revision ID | Description | Status |
|---|---|---|
| `0001_initial_auth` | Create `users` and `refresh_tokens` tables | Applied & verified |
| `0002_documents_and_chunks` | Create `documents`, `document_chunks`, and `document_chunks_faiss_id_seq` | Applied & verified |
| `0003_agent_telemetry` | Create `agent_runs` and `tool_executions` tables | Applied & verified |

---

## 4. Planned Future Tables (Not Yet Implemented)
- **Phase 6:** `conversations`, `messages`, `approval_requests`, `approval_events`, plus LangGraph-managed checkpoint tables (`AsyncPostgresSaver`)
- **Phase 7:** `research_reports`
- **Phase 8:** `audit_logs`
- **Phase 9:** `evaluation_runs`, `evaluation_results`
