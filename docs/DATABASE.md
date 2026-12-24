# Database Schema & Migrations

> **Status:** Phase 1 (`users`, `refresh_tokens`), Phase 2 (`documents`, `document_chunks`, `document_chunks_faiss_id_seq`), Phase 3 (`agent_runs`, `tool_executions`), Phase 4 (`0004_knowledge_telemetry`), Phase 5 (`0005_business_operations`), Phase 6 (`0006_conversations_and_approvals` + LangGraph checkpoints), and Phase 7 (`research_reports`, `research_sources`, `0007_research_reports`) implemented via Alembic revisions `0001_initial_auth` through `0007_research_reports`. Future-phase tables remain **Planned**.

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

### `agent_runs` (Phase 3, extended in Phase 4)
Records non-sensitive LangGraph workflow execution telemetry without storing raw sensitive prompts, retrieved document excerpts, tool payloads, or hidden chain-of-thought.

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
| `retrieval_mode` | `VARCHAR(32)` | Yes | — | Phase 4: `hybrid`, `vector`, `keyword`, or `none` |
| `retrieval_duration_ms` | `INTEGER` | Yes | — | Phase 4: hybrid retrieval execution duration (ms) |
| `retrieved_candidate_count` | `INTEGER` | Yes | — | Phase 4: raw candidate count returned before packing |
| `selected_evidence_count` | `INTEGER` | Yes | — | Phase 4: bounded evidence items supplied to LLM (`EV-1`..) |
| `citation_count` | `INTEGER` | Yes | — | Phase 4: verified citations count (`>= 0`) |
| `answer_status` | `VARCHAR(32)` | Yes | — | Phase 4: `answered`, `partial_answer`, `insufficient_evidence` |
| `generation_duration_ms` | `INTEGER` | Yes | — | Phase 4: grounded LLM generation + validation duration (ms) |
| `operations_status` | `VARCHAR(32)` | Yes | — | Phase 5/6 status (`completed`, `pending_approval`, `approved_executed`, etc.) |
| `business_reference_count` | `INTEGER` | Yes | — | Phase 5/6: verified business record reference count (`>= 0`) |
| `conversation_id` | `UUID` | Yes | `FK -> conversations.id (SET NULL)`, `INDEX` | Phase 6: optional parent conversation |
| `approval_request_id` | `UUID` | Yes | `FK -> approval_requests.id (SET NULL)`, `INDEX` | Phase 6: linked HITL approval request |
| `approval_wait_ms` | `INTEGER` | Yes | — | Phase 6: wait duration between proposal & resolution |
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

### Business Operations Tables (Phase 5/6 — Composite Owner Integrity)
All business monetary amounts use `NUMERIC(12, 2)` Decimal precision and UTC timestamps. Phase 6 (`0006_conversations_and_approvals`) adds composite owner unique/foreign keys (`uq_customers_id_owner`, `uq_orders_id_owner`, `uq_invoices_id_owner`, and matching `fk_*_owner` constraints) so child business rows cannot cross `owner_user_id` boundaries, plus unique `source_approval_id` (`FK -> approval_requests.id ON DELETE SET NULL`) on `refunds` and `support_tickets` for DB-level execution idempotency.

| Table | Purpose | Key Constraints / Indexes | Notable Columns |
|---|---|---|---|
| `customers` | Authorized customer accounts | `PK`, `FK owner_user_id`, `UNIQUE(id, owner_user_id)`, `UNIQUE(customer_reference)`, `INDEX(owner_user_id, customer_reference)` | `customer_reference` (`CUST-1001`), `name`, `company_name`, `email`, `status` |
| `orders` | Customer purchase orders | `PK`, `FK owner_user_id`, `FK (customer_id, owner_user_id)`, `UNIQUE(id, owner_user_id)`, `UNIQUE(order_reference)`, `CHECK(total_amount >= 0)` | `order_reference` (`ORD-1001`), `status`, `order_date`, `delivery_date`, `total_amount`, `currency` |
| `order_items` | SKU line items per order | `PK`, `FK order_id -> orders.id (CASCADE)`, `CHECK(quantity > 0)` | `sku`, `product_name`, `quantity`, `unit_price`, `line_total` |
| `invoices` | Invoices linked to orders | `PK`, `FK owner_user_id`, `FK (order_id, owner_user_id)`, `UNIQUE(id, owner_user_id)`, `UNIQUE(invoice_reference)` | `invoice_reference` (`INV-1001`), `amount`, `currency`, `status` |
| `payments` | Payment records (no PAN/CVV) | `PK`, `FK owner_user_id`, `FK (order_id, owner_user_id)`, `FK (invoice_id, owner_user_id)`, `UNIQUE(payment_reference)` | `payment_reference` (`PAY-1001`), `amount`, `status`, `payment_method_category` |
| `support_tickets` | Customer tickets (untrusted body) | `PK`, `FK owner_user_id`, `FK (customer_id, owner_user_id)`, `FK (order_id, owner_user_id)`, `UNIQUE(ticket_reference)`, `UNIQUE(source_approval_id)` | `ticket_reference` (`TKT-1001`), `subject`, `description`, `priority`, `status`, `source_approval_id` |
| `refunds` | Synthetic refund records | `PK`, `FK owner_user_id`, `FK (order_id, owner_user_id)`, `UNIQUE(refund_reference)`, `UNIQUE(source_approval_id)` | `refund_reference` (`REF-1001`), `amount`, `currency`, `status`, `reason`, `source_approval_id` |

### Conversations, Approvals & LangGraph Checkpoints (Phase 6)
LangGraph execution checkpoints (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`) are created and managed solely by `AsyncPostgresSaver.setup()`, separate from relational user display & approval tables:

| Table | Purpose | Key Constraints / Indexes | Notable Columns |
|---|---|---|---|
| `conversations` | User-owned conversation headers | `PK`, `FK owner_user_id`, `UNIQUE(id, owner_user_id)`, `UNIQUE(thread_id)`, `CHECK(status IN active/archived)` | `thread_id`, `title`, `status`, `last_message_at`, `archived_at` |
| `conversation_messages` | User-visible chat turns | `PK`, `FK (conversation_id, owner_user_id)`, `UNIQUE(conversation_id, sequence_number)`, `CHECK(role IN user/assistant)` | `role`, `content`, `sequence_number`, `agent_run_id`, `display_metadata` |
| `approval_requests` | HITL action approval queue | `PK`, `FK owner_user_id`, `FK (conversation_id, owner_user_id)`, partial `UNIQUE(thread_id) WHERE status IN ('pending','approved','executing')`, `CHECK(approval_separation_of_duties)` | `action_type`, `action_payload`, `action_summary`, `risk_level`, `status`, `decided_by_user_id`, `expires_at` |
| `approval_audit_logs` | Immutable approval audit trail | `PK`, `FK approval_request_id (CASCADE)`, `CHECK(event_type IN ...)` | `actor_user_id`, `event_type`, `previous_status`, `new_status`, `details` |

#### Checkpoint Retention Policy & Pre-Production Plan (Phase 6.1 Finding)
- **Current State:** `langgraph-checkpoint-postgres==3.3.0` stores graph blobs cleanly (~`868 KiB` for `53` smoke-run rows), and **no automated checkpoint TTL/pruning job is active yet**. In sustained production traffic, `checkpoints`, `checkpoint_blobs`, and `checkpoint_writes` will grow over time.
- **Required Safe Cleanup Rules (Pre-Production Gate):**
  1. Never prune checkpoints belonging to active (`status = 'active'`) conversations or any `thread_id` referenced by an active/recoverable approval (`approval_requests.status IN ('pending', 'approved', 'executing')`).
  2. Restrict future automated cleanup to `archived` conversations (or orphaned stateless threads) older than a configured retention window (e.g., `CHECKPOINT_RETENTION_DAYS`) where all associated `approval_requests` are terminal (`executed`, `rejected`, `cancelled`, `expired`, `failed`).
  3. Preserve relational `conversations`, `conversation_messages`, `agent_runs`, and `approval_audit_logs` even after low-level `checkpoint_*` rows are pruned.

---

## 3. Migration History

| Revision ID | Description | Status |
|---|---|---|
| `0001_initial_auth` | Create `users` and `refresh_tokens` tables | Applied & verified |
| `0002_documents_and_chunks` | Create `documents`, `document_chunks`, and `document_chunks_faiss_id_seq` | Applied & verified |
| `0003_agent_telemetry` | Create `agent_runs` and `tool_executions` tables | Applied & verified |
| `0004_knowledge_telemetry` | Add Phase 4 retrieval/generation/citation telemetry columns to `agent_runs` | Applied & verified |
| `0005_business_operations` | Create 7 Phase 5 business tables and add `operations_status`/`business_reference_count` on `agent_runs` | Applied & verified |
| `0006_conversations_and_approvals` | Create `conversations`, `conversation_messages`, `approval_requests`, `approval_audit_logs`; extend `agent_runs` (`awaiting_approval`, `conversation_id`, `approval_request_id`, `approval_wait_ms`); add composite owner FKs and `source_approval_id` provenance on `refunds`/`support_tickets` | Applied & verified |
| `0007_research_reports` | Create `research_reports` and `research_sources` with composite owner FKs (`fk_research_reports_conv_owner`, `fk_research_reports_run_owner`), unique `agent_run_id`, unique `(research_report_id, source_reference)`/`canonical_url`, plus 10 nullable Phase 7 research telemetry columns on `agent_runs` | Applied & verified |
| `0008_security_guardrails` | Create `security_events` table and add `guardrail_action`, `guardrail_reason_code`, and `output_redacted_count` columns on `agent_runs` | Applied & verified |

### Research Reports & Sources (Phase 7)
| Table | Purpose | Key Constraints / Indexes | Notable Columns |
|---|---|---|---|
| `research_reports` | Persisted structured web research artifacts | `PK`, `FK owner_user_id (CASCADE)`, `FK (conversation_id, owner_user_id)`, `FK (agent_run_id, owner_user_id)`, `UNIQUE(agent_run_id)`, `CHECK(status IN completed/partial/insufficient_evidence/failed)`, `INDEX(owner_user_id, created_at)` | `title`, `objective`, `executive_summary`, `status`, `report_json`, `report_markdown`, `search_queries_json`, `search_attempt_count`, `successful_search_count`, `failed_search_count`, `iteration_count`, `source_count`, `citation_count`, `estimated_credits` |
| `research_sources` | Normalized deduplicated URL citations per report | `PK`, `FK research_report_id (CASCADE)`, `FK owner_user_id (CASCADE)`, `UNIQUE(research_report_id, source_reference)`, `UNIQUE(research_report_id, canonical_url)` | `source_reference` (`SRC-1`), `title`, `url`, `canonical_url`, `domain`, `source_type`, `excerpt`, `query_used`, `published_at`, `relevance_score`, `cited_in_report`, `display_order` |

### Security Audit Events (Phase 8)
| Table | Purpose | Key Constraints / Indexes | Notable Columns |
|---|---|---|---|
| `security_events` | Non-sensitive security, guardrail, rate-limit, and runtime reliability audit log | `PK`, `UNIQUE(event_id)`, `FK agent_run_id (SET NULL)`, `FK user_id (SET NULL)`, `INDEX(created_at DESC)`, `INDEX(event_category, created_at DESC)` | `event_id`, `request_id`, `event_category`, `severity`, `policy_id`, `reason_code`, `action_outcome`, `route_path`, `duration_ms`, `created_at` |

---

## 4. Planned Future Tables (Not Yet Implemented)
- **Phase 9:** `evaluation_runs`, `evaluation_results`
