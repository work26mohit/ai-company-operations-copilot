# Security Architecture & Controls

> **Status:** Covers implemented Phase 1 authentication/infrastructure controls, Phase 2 document/retrieval isolation, and Phase 3 agent/LLM execution boundaries, plus planned Phase 4–10 controls.

---

## 1. Implemented Security Controls (Phase 1)

### Password & Credential Security
- **Argon2id Hashing:** Passwords are hashed using `pwdlib[argon2]` (`PasswordHash.recommended()`), providing memory-hard hashing without legacy `passlib` dependencies.
- **Timing Equalization:** Login invokes a dummy Argon2id check when an email does not exist to reduce user-enumeration timing signals.
- **No Hash Exposure:** `UserRead` Pydantic schemas never include `hashed_password`.

### Token & Browser Session Security
- **Access Tokens in Memory:** Short-lived PyJWT HS256 access tokens (`JWT_ACCESS_TOKEN_EXPIRE_MINUTES=15`) are stored strictly in frontend JavaScript memory (`tokenStore.ts`) and never written to `localStorage` or `sessionStorage`.
- **HttpOnly Refresh Cookies:** Refresh tokens use `httponly=True`, `samesite="lax"`, `path="/api/v1/auth"`, and `secure=True` automatically when `APP_ENV=production` (or `COOKIE_SECURE=true`).
- **Hashed Refresh Storage:** Only SHA-256 hex digests of high-entropy random refresh tokens (`secrets.token_urlsafe(48)`) are stored in `refresh_tokens`.
- **Refresh Rotation & Reuse Detection:** Every `/auth/refresh` revokes the presented token and issues a new one atomically. Presenting an already-revoked token triggers immediate revocation of **all** active refresh tokens for that user.
- **CSRF Protection:** Cookie-based `/auth/refresh` and `/auth/logout` require a double-submit `X-CSRF-Token` header matching the `copilot_csrf_token` cookie (verified via `hmac.compare_digest`), plus `Origin` header validation against `BACKEND_CORS_ORIGINS`.

### Authorization & Anti-Escalation
- **RBAC Dependencies:** Routes enforce `require_admin` (`admin` only) and `require_employee_or_admin`.
- **No Self-Assigned Admin Role:** `RegisterRequest` uses `ConfigDict(extra="forbid")` and `AuthService.register_employee` hardcodes `UserRole.EMPLOYEE`.
- **Secure Admin Bootstrap:** Initial administrators are provisioned exclusively via `python -m app.cli.create_admin` reading `INITIAL_ADMIN_*` environment variables, which refuses to escalate existing employee accounts.
- **Active Account Enforcement:** Inactive accounts (`is_active=False`) are rejected during login, refresh, and Bearer JWT authentication (`get_current_user`).

### Configuration, Logging & Container Isolation
- **Production Config Guards:** `Settings` rejects `DEBUG=true`, wildcard CORS (`*`), short JWT secrets (`<32` chars), or placeholder secrets when `APP_ENV=production`.
- **Log Redaction:** `JsonLogFormatter` scrubs sensitive keys (`password`, `secret`, `token`, `authorization`, `cookie`, `jwt`, `api_key`) and `Bearer <token>` strings.
- **Safe Error Handling:** Unhandled exceptions return generic `500` responses with correlation IDs (`X-Request-ID`) and never expose stack traces or DB URIs.
- **Container & Network Hardening:** Backend runs as non-root `appuser`. PostgreSQL (`5432`) and Redis (`6379`) are exposed **only** on the internal Docker bridge network (`copilot_net`), not published to host/public interfaces.

---

## 2. Implemented Security Controls (Phase 2)

### Secure File Upload & Storage
- **Multi-Layer Validation:** Validates allowed extensions (`pdf`, `docx`, `csv`, `txt`), declared MIME compatibility, file magic bytes (`%PDF-`), DOCX ZIP structure (`[Content_Types].xml`, `word/document.xml`, and 100 MB uncompressed ZIP-bomb cap), absence of binary NUL bytes in TXT/CSV, empty-file rejection, and streaming chunked max-size enforcement (`10 MB` default).
- **Path Traversal Prevention:** User-supplied filenames are sanitized for display; files are stored strictly under UUID keys (`users/<owner_user_id>/<document_id>.<ext>`) with `Path.resolve()` containment checks outside any static web root.
- **No Unsafe Deserialization:** FAISS and BM25 indexes use native FAISS binary format + JSON metadata/corpora (`os.replace()` atomic swaps), never Python `pickle`.

### Strict Per-User Retrieval Isolation
- **Isolated Indexes:** Each user owns dedicated directories (`DATA_DIR/faiss/<user_id>/` and `DATA_DIR/bm25/<user_id>/`).
- **Defense-in-Depth SQL Filtering:** Every metadata read, vector hydration (`get_chunks_by_faiss_ids_for_owner`), reprocess, and delete query filters explicitly by `owner_user_id == current_user.id` and `processing_status == 'completed'`.
- **Concurrent Write Protection:** Index mutations are serialized per user via Redis distributed locks (`lock:faiss:<user_id>`, `lock:bm25:<user_id>`) + local thread locks.

---

## 3. Implemented Security Controls (Phase 3)

### LLM Gateway & Identity Isolation
- **No Key Exposure:** `GEMINI_API_KEY`, `GROQ_API_KEY`, and `OPENAI_API_KEY` are stored strictly in backend `SecretStr` settings, passed per-call in-process to `ChatLiteLLM`, and never returned via `/api/v1/agents/capabilities`, `/api/v1/agents/run`, or frontend bundles.
- **No Identity/Role Spoofing:** `AgentRunRequest` sets `ConfigDict(extra="forbid")`, rejecting client-supplied `user_id` or `role` payloads (`422`). LangGraph initial state populates `user_id` and `user_role` exclusively from the verified JWT session.
- **Strict Run Ownership:** `GET /api/v1/agents/runs` and `GET /api/v1/agents/runs/{run_id}` filter strictly by `owner_user_id == current_user.id`.
- **Safe Startup Behavior:** `LITELLM_LOCAL_MODEL_COST_MAP=True` prevents outbound startup fetches to GitHub cost maps.

### Controlled Tool Calling & Execution Bounds
- **Explicit Tool Allowlisting:** `ToolRegistry` maintains an explicit allowlist (`calculate`, `get_current_datetime`, `get_platform_capabilities`). Unknown tools (`execute_python`, `shell`, etc.) are denied before any handler executes.
- **Schema & Domain Validation:** All tool arguments are validated against strict Pydantic v2 models (`ConfigDict(extra="forbid")`, finite floats, valid `ZoneInfo` timezones, zero arbitrary `eval()`/`exec()`/SQL/filesystem calls).
- **Per-Tool RBAC & Timeouts:** `ToolRegistry.execute_tool` checks `user_role in tool_def.allowed_roles` and bounds runtime with `asyncio.wait_for(..., timeout=tool_def.timeout_seconds)`.
- **Bounded Graph Execution:** Workflow execution enforces `AGENT_MAX_INPUT_CHARS`, `AGENT_MAX_STEPS`, `AGENT_MAX_TOOL_CALLS`, `AGENT_MAX_EXECUTION_SECONDS`, and LangGraph `recursion_limit`, plus zero raw prompt or hidden chain-of-thought storage in `agent_runs`/`tool_executions`.

---

## 4. Planned Security Controls (Phases 4–10)
- **Phase 4–6:** Untrusted document delimiters for RAG context, business tool RBAC, and LangGraph `interrupt()` HITL approval gates before any mutating tool runs.
- **Phase 8:** Adversarial prompt-injection filters, PII redaction middleware, Redis-backed per-user rate limiting, security headers middleware, and persistent `audit_logs`.
- **Phase 10:** Nginx HTTPS TLS termination, restricted EC2 security groups, IAM least privilege.
