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

## 4. Implemented Agent Foundation Endpoints (Phase 3)

All endpoints below require `Authorization: Bearer <access_token>` and enforce `owner_user_id == current_user.id`. Trusted user IDs and roles are injected strictly from the authenticated JWT session; client attempts to pass identity fields are rejected (`422`).

### `GET /api/v1/agents/capabilities`
Returns active Phase 3 models, fallback status, execution guardrails/limits, supported vs unavailable future intents, and registered demonstration tools permitted for the user's role. Never exposes API keys.
- **Responses:** `200 OK` (`AgentCapabilitiesResponse`), `401 Unauthorized`

### `POST /api/v1/agents/run`
Executes the stateless Phase 3 LangGraph workflow (`validate_input -> classify_intent -> conditional route -> generate_response / execute_tools / handle_unavailable_intent -> format_final_response`) and records `AgentRun` + `ToolExecution` telemetry.
- **Request Body (`extra="forbid"`):**
  ```json
  {
    "message": "What is 145 * 24?"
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
      "duration_ms": 1240
    }
    ```
  - `400 Bad Request`: Empty message or exceeds `AGENT_MAX_INPUT_CHARS`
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

## 5. Planned Future Endpoints (Not Yet Implemented)

- **Phase 4:** Grounded Knowledge Assistant RAG Q&A integration
- **Phase 5–6:** Operations Agent endpoints, `/conversations`, `/approvals` (HITL)
- **Phase 7:** `/research`
- **Phase 9:** `/evaluations`
