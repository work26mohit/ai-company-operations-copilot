# API Reference

> **Base URL (Local Dev):** `http://localhost:8000/api/v1` (or `http://localhost:<BACKEND_PORT>/api/v1`)  
> **Interactive OpenAPI Docs:** `/docs` (enabled when `APP_ENV != production`)

---

## 1. Error Envelope

All errors return a safe, structured JSON envelope without stack traces or internal infrastructure details:

```json
{
  "detail": "Human-readable error description",
  "code": "authentication_failed",
  "request_id": "uuid-correlation-id"
}
```

---

## 2. Implemented Endpoints (Phase 1)

### `GET /api/v1/health`
Reports application status and PostgreSQL/Redis availability without exposing URIs or credentials.
- **Auth:** Public
- **Responses:**
  - `200 OK`: `{"status": "healthy", "environment": "development", "dependencies": {"database": "ok", "redis": "ok"}}`
  - `503 Service Unavailable`: `{"status": "unhealthy", "environment": "development", "dependencies": {"database": "ok", "redis": "unavailable"}}`

---

### `POST /api/v1/auth/register`
Self-registers a new **employee** user. Any attempt to pass extra fields (such as `role`) is rejected (`422`).
- **Auth:** Public
- **Request Body:**
  ```json
  {
    "email": "alex@company.com",
    "full_name": "Alex Morgan",
    "password": "Password123"
  }
  ```
- **Responses:**
  - `201 Created`: `UserRead` (`id`, `email`, `full_name`, `role`, `is_active`, `created_at`, `updated_at`)
  - `409 Conflict`: Email already registered
  - `422 Unprocessable Content`: Validation failure or extra forbidden field

---

### `POST /api/v1/auth/login`
Authenticates email/password, returns short-lived JWT access token in response body, sets `HttpOnly` refresh cookie (`copilot_refresh_token`, path `/api/v1/auth`), and sets readable CSRF cookie (`copilot_csrf_token`, path `/`).
- **Auth:** Public
- **Request Body:**
  ```json
  {
    "email": "alex@company.com",
    "password": "Password123"
  }
  ```
- **Responses:**
  - `200 OK`:
    ```json
    {
      "access_token": "<jwt>",
      "token_type": "bearer",
      "expires_in": 900,
      "user": { "...": "UserRead" }
    }
    ```
  - `401 Unauthorized`: Invalid credentials or inactive user

---

### `POST /api/v1/auth/refresh`
Rotates the `HttpOnly` refresh token cookie inside a database transaction and returns a fresh access token. Detects reuse of already-revoked tokens and revokes all user sessions on reuse.
- **Auth:** `copilot_refresh_token` cookie + `X-CSRF-Token` header matching `copilot_csrf_token` cookie + allowed `Origin`
- **Responses:**
  - `200 OK`: `AuthResponse` + rotated cookies
  - `401 Unauthorized`: Missing/expired/revoked token, reuse detected, or CSRF/Origin failure

---

### `POST /api/v1/auth/logout`
Revokes the current refresh token in PostgreSQL and clears authentication/CSRF cookies.
- **Auth:** `copilot_refresh_token` cookie + `X-CSRF-Token` header matching `copilot_csrf_token` cookie
- **Responses:**
  - `200 OK`: `{"message": "Logged out successfully"}`
  - `401 Unauthorized`: CSRF/Origin validation failure

---

### `GET /api/v1/users/me`
Returns the profile of the currently authenticated active user (`admin` or `employee`).
- **Auth:** `Authorization: Bearer <access_token>`
- **Responses:**
  - `200 OK`: `UserRead`
  - `401 Unauthorized`: Missing, invalid, or expired token, or inactive user

---

### `GET /api/v1/users`
Returns paginated workspace users. Restricted strictly to administrators.
- **Auth:** `Authorization: Bearer <access_token>` + `role == admin`
- **Query Params:** `limit` (1–100, default 50), `offset` (>=0, default 0)
- **Responses:**
  - `200 OK`: `{"items": [UserRead], "total": 1}`
  - `401 Unauthorized`: Missing/invalid JWT
  - `403 Forbidden`: Authenticated user has `employee` role

---

## 3. Implemented Knowledge & Retrieval Endpoints (Phase 2)

All endpoints below require `Authorization: Bearer <access_token>` and strictly enforce `owner_user_id == current_user.id`.

### `POST /api/v1/documents/upload`
Multipart upload (`file`) for `.pdf`, `.docx`, `.csv`, or `.txt`. Validates extension, MIME, magic bytes / DOCX ZIP structure, empty files, and max size (`10 MB` default); computes SHA-256; stores bytes under UUID key; queues Celery ingestion task.
- **Responses:** `202 Accepted` (`DocumentUploadResponse`), `400 Bad Request`, `409 Conflict` (duplicate checksum), `413 Payload Too Large`, `502 Bad Gateway` (queue unavailable)

### `GET /api/v1/documents`
Lists paginated documents owned by the authenticated user (`limit` 1–100, `offset` >= 0).
- **Responses:** `200 OK` (`DocumentListResponse`)

### `GET /api/v1/documents/{document_id}`
Returns metadata and processing status for an owned document.
- **Responses:** `200 OK` (`DocumentRead`), `404 Not Found` (not owned or nonexistent)

### `POST /api/v1/documents/{document_id}/reprocess`
Re-queues an owned document for parsing, chunking, embedding, and indexing.
- **Responses:** `202 Accepted` (`DocumentRead`), `404 Not Found`, `409 Conflict` (currently processing)

### `POST /api/v1/documents/reindex`
Queues a safe user-wide FAISS & BM25 rebuild from stored PostgreSQL chunks (used when embedding model/dimension changes or recovering disk indexes).
- **Responses:** `202 Accepted` (`MessageResponse`)

### `DELETE /api/v1/documents/{document_id}`
Deletes an owned document and cascades DB chunks, removes FAISS vectors (`IDSelectorBatch`), rebuilds user BM25 index, and deletes stored raw bytes.
- **Responses:** `200 OK` (`MessageResponse`), `404 Not Found`

### `POST /api/v1/retrieval/search`
Executes user-isolated semantic (`vector`), keyword (`keyword`), or Reciprocal Rank Fusion (`hybrid`) search.
- **Request Body:**
  ```json
  {
    "query": "deployment approval policy",
    "mode": "hybrid",
    "top_k": 5,
    "document_ids": null
  }
  ```
- **Responses:** `200 OK` (`RetrievalSearchResponse` with `chunk_id`, `document_id`, `filename`, `relevant_text`, `score`, `retrieval_source`, `chunk_index`, `page_number`, `section_title`, `metadata`), `409 Conflict` (incompatible index configuration requiring `/documents/reindex`)

---

## 4. Implemented Agent, Knowledge & Operations Endpoints (Phases 3–5)

All endpoints below require `Authorization: Bearer <access_token>` and enforce `owner_user_id == current_user.id` (or explicit `admin` read oversight on `/api/v1/operations/*` and Operations agent lookups). Trusted user IDs and roles are injected strictly from the authenticated JWT session; client attempts to pass identity fields are rejected (`422`).

### `GET /api/v1/agents/capabilities`
Returns active Phase 6 models, fallback status, execution/memory/approval limits (`max_steps`, `max_tool_calls`, `max_tool_result_chars`, `knowledge_retrieval_top_k`, `knowledge_max_context_chars`, `conversation_max_context_messages`, `conversation_max_context_chars`, `approval_expiration_hours`), supported (`["general", "knowledge", "operations"]`) vs unavailable future intents (`["research"]`), and all 13 registered tools permitted for the user's role with `action_classification` (`read_only` or `approval_required`). Never exposes API keys.
- **Responses:** `200 OK` (`AgentCapabilitiesResponse`), `401 Unauthorized`

### `POST /api/v1/agents/run`
Executes the durable LangGraph workflow (`AsyncPostgresSaver` when configured) across General Assistant + safe tools (Phase 3), Knowledge Assistant Agentic RAG with verified citations (Phase 4), Operations multi-tool lookups (Phase 5), and Persistent Conversations + HITL Approval Interrupts (Phase 6):
- Request accepts optional `conversation_id` (`UUID | null`); rejects archived conversations (`400`) and busy or pending-approval threads (`409 Conflict`).
- When an `approval_required` tool (`request_refund`, `create_support_ticket`) passes proposal validation, LangGraph persists `ApprovalRequest` (`pending`) and suspends at `await_human_approval` (`interrupt()`), returning `execution_status="awaiting_approval"`, `requires_approval=true`, and `pending_approval`.
- Records safe non-sensitive `AgentRun` + `ToolExecution` telemetry without persisting hidden chain-of-thought or customer payment credentials.
- **Request Body (`extra="forbid"`):**
  ```json
  {
    "message": "What is 145 * 24?",
    "conversation_id": null
  }
  ```
- **Responses:**
  - `200 OK`:
    ```json
    {
      "run_id": "uuid",
      "final_response": "145 multiplied by 24 equals 3480.",
      "detected_intent": "general",
      "intent_confidence": 0.96,
      "execution_status": "completed",
      "actual_provider": "gemini",
      "actual_model": "gemini/gemini-3.5-flash-lite",
      "fallback_used": false,
      "tool_executions": [
        {
          "tool_name": "calculate",
          "status": "completed",
          "duration_ms": 1,
          "safe_error_category": null
        }
      ],
      "token_usage": {
        "input_tokens": 180,
        "output_tokens": 42,
        "total_tokens": 222
      },
      "duration_ms": 1240,
      "answer_status": null,
      "citations": [],
      "retrieval_mode": null,
      "retrieved_chunk_count": null,
      "retrieval_duration_ms": null,
      "generation_duration_ms": null,
      "operations_status": null,
      "business_references": []
    }
    ```
  - **Knowledge Response Fields (populated when `detected_intent == "knowledge"`):**
    - `answer_status`: `"answered"`, `"partial_answer"`, or `"insufficient_evidence"`
    - `citations`: verified `CitationReference[]` (`evidence_id`, `document_id`, `document_name`, `chunk_id`, `chunk_index`, `page_number`, `retrieval_source`, `excerpt`) resolved exclusively from server-side retrieval + PostgreSQL ownership checks
    - `retrieval_mode`: `"hybrid"` (or configured mode) / `"none"` when user has no accessible completed documents
    - `retrieved_chunk_count`, `retrieval_duration_ms`, `generation_duration_ms`
  - **Operations & Approval Response Fields (populated when `detected_intent == "operations"`):**
    - `operations_status`: `"completed"`, `"partial"`, `"not_found"`, `"insufficient_info"`, `"read_only_refusal"`, `"pending_approval"`, `"approved_executed"`, `"rejected"`, `"cancelled"`, `"expired"`, or `"approval_failed"`
    - `business_references`: server-verified `BusinessRecordReference[]` (`reference_id`, `record_type`, `status`, `summary`)
    - `requires_approval`: `boolean`, plus `pending_approval` (`PendingApprovalSummary | null`) when paused at HITL checkpoint
  - **Research Response Fields (populated when `detected_intent == "research"`):**
    - `research_report_id`: `UUID | null` (persisted report ID when created or referenced)
    - `research_status`: `"completed"`, `"partial"`, `"insufficient_evidence"`, or `"failed"`
    - `research_report`: `ResearchReportOutput | null` (structured title, objective, executive summary, findings `[SRC-N]`, sections, comparison matrix, recommendations, limitations, unanswered questions, status)
    - `research_sources`: deduplicated `NormalizedResearchSource[]` (`source_id`, `title`, `url`, `domain`, `source_type`, `excerpt`, `published_at?`, `score?`, `query_used`)
    - `research_source_count`, `research_citation_count`, `research_search_attempt_count`, `research_iteration_count`, `research_duration_ms`, `estimated_search_credits`, `research_stages_completed`
  - `400 Bad Request`: Empty/archived message or exceeds `AGENT_MAX_INPUT_CHARS`
  - `409 Conflict`: Concurrent execution or pending approval already blocks the conversation thread
  - `422 Unprocessable Content`: Schema violation or forbidden extra fields (`user_id`, `role`, etc.)
  - `502 Bad Gateway`: Missing configured primary LLM provider, invalid structured output after bounded repair, workflow timeout, or upstream provider failure

### `GET /api/v1/agents/runs`
Lists paginated `AgentRun` telemetry records strictly owned by `current_user`.
- **Query Params:** `limit` (1–100, default `20`), `offset` (>= 0, default `0`)
- **Responses:** `200 OK` (`AgentRunListResponse`)

### `GET /api/v1/agents/runs/{run_id}`
Returns execution summary and child `tool_executions` for an owned `AgentRun`.
- **Responses:** `200 OK` (`AgentRunRead`), `404 Not Found` (not owned or nonexistent)

---

## 5. Read-Only Business Operations Explorer Endpoints (Phase 5)

All routes enforce `Authorization: Bearer <access_token>` and `BusinessAccessScope` (`owner_user_id == current_user.id` for `employee`, full read oversight for `admin`). Pagination bounds: `limit` (1–50, default 20), `offset` (>= 0).

- `GET /api/v1/operations/customers` -> `CustomerListResponse` (returns masked emails, zero raw sensitive fields)
- `GET /api/v1/operations/orders` -> `OrderListResponse`
- `GET /api/v1/operations/invoices` -> `InvoiceListResponse`
- `GET /api/v1/operations/tickets` -> `SupportTicketListResponse` (sanitized untrusted summaries)

---

## 6. Persistent Conversations Endpoints (Phase 6 — Strict Owner Privacy)

All routes enforce `owner_user_id == current_user.id` (no admin read bypass) and never expose internal `thread_id` or raw LangGraph checkpoints:

- `GET /api/v1/conversations` (`include_archived`, `limit`, `offset`) -> `ConversationListResponse`
- `POST /api/v1/conversations` (`title?`, CSRF check when cookie sent) -> `201 Created` (`ConversationRead`)
- `GET /api/v1/conversations/{conversation_id}` (`limit`, `offset`) -> `ConversationDetailResponse` (`conversation`, chronological `messages`, and active `pending_approval`)
- `PATCH /api/v1/conversations/{conversation_id}` (`title`) -> `ConversationRead`
- `POST /api/v1/conversations/{conversation_id}/archive` -> `ConversationRead` (`409` if an active approval is pending)

---

## 7. Human-in-the-Loop Approval Endpoints (Phase 6)

- `GET /api/v1/approvals` (`status?`, `limit`, `offset`) -> `ApprovalListResponse` (employees see own requests; admins view full queue)
- `GET /api/v1/approvals/{approval_id}` -> `ApprovalDetailResponse` (`approval` + chronological `audit_logs`)
- `POST /api/v1/approvals/{approval_id}/approve` (Admin only, `actor.id != owner_user_id`, optional `reason`) -> resumes LangGraph `Command(resume=...)`, executes transactional idempotent write, returns `ApprovalDecisionResponse`
- `POST /api/v1/approvals/{approval_id}/reject` (Admin only, `actor.id != owner_user_id`, optional `reason`) -> resumes LangGraph cleanly without mutating business tables
- `POST /api/v1/approvals/{approval_id}/cancel` (Requester owner only while `pending`) -> cancels and closes interrupted checkpoint cleanly
- `POST /api/v1/approvals/{approval_id}/recover` (Admin only) -> idempotently reconciles interrupted `approved`/`executing` workflows using `source_approval_id` provenance

---

## 8. Multi-Step Research Report Endpoints (Phase 7 — Strict Owner Isolation)

All routes enforce `Authorization: Bearer <access_token>` and `owner_user_id == current_user.id` without admin read bypass (`404 Not Found` on non-owned reports):

- `GET /api/v1/research` (`limit`, `offset`) -> `ResearchReportListResponse` (paginated `ResearchReportSummary[]` ordered newest first + `total`)
- `GET /api/v1/research/{report_id}` -> `ResearchReportDetailResponse` (full persisted structured `report` + ordered `sources`)
- `GET /api/v1/research/{report_id}/sources` -> `ResearchSourceListResponse` (paginated/ordered normalized `sources` + `total`)

---

## 9. Security, Readiness & Reliability Controls (Phase 8)

- `GET /api/v1/readiness` (Public safe summary) -> `ReadinessResponse` (`status`: `initializing | ready | degraded | unavailable`, `litellm_loaded`, `primary_configured`, `fallback_configured`, `research_configured`, `last_error_category`, `updated_at`) without exposing secrets; returns `503` when `status == "unavailable"`.
- `GET /api/v1/security/summary` (Admin only; `403` for employees) -> `SecuritySummaryResponse` (`total_events_24h`, `blocked_requests_24h`, `rate_limit_events_24h`, `ai_runtime_status`, `category_counts`, `recent_events`).
- `GET /api/v1/security/events` (`limit`, `offset`; Admin only; `403` for employees) -> `SecurityEventListResponse` (paginated sanitized `SecurityEventRead` items, zero raw prompts or PII).
- **Standardized Security/Reliability Error Codes:**
  - `400 guardrail_blocked | direct_prompt_injection_detected | input_secret_detected | repeated_token_attack_detected | sensitive_search_query`
  - `413 payload_too_large` (enforced via `MAX_REQUEST_BODY_BYTES`, exempting streaming `/documents/upload` which enforces `MAX_UPLOAD_SIZE_MB`)
  - `429 rate_limit_exceeded` (includes numeric `Retry-After` response header)
  - `503 ai_runtime_initializing | security_control_unavailable | checkpoint_pool_timeout | checkpoint_storage_unavailable`
  - `ApprovalDecisionResponse.execution_outcome = "pending_reconciliation"` when post-decision approval resumption times out safely, avoiding duplicate-mutation retries.

---

## 10. Planned Future Endpoints (Not Yet Implemented)

- **Phase 9:** `/evaluations`
