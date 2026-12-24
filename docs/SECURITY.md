# Security Architecture & Controls

> **Status:** Covers implemented Phase 1 authentication/infrastructure controls, Phase 2 document/retrieval isolation, Phase 3 agent/LLM execution boundaries, Phase 4 Knowledge RAG provenance & prompt isolation, Phase 5 Business Operations controls, Phase 6 persistent conversation privacy & HITL approval safety, Phase 7 Research Agent & Tavily search safety controls, and Phase 8 AI guardrails, rate limiting, search quotas & runtime reliability, plus planned Phase 10. See also [docs/THREAT_MODEL.md](THREAT_MODEL.md).

---

## 1. Implemented Security Controls (Phase 1)

### Password & Credential Security
- **Argon2id Hashing:** Passwords are hashed using `pwdlib[argon2]` configured with OWASP baseline `Argon2Hasher(time_cost=2, memory_cost=19456, parallelism=1)`, transparently upgrading legacy `64 MiB` hashes in-place via `verify_and_update()` on successful login without passlib dependencies.
- **Timing Equalization:** Login invokes a lazily initialized dummy Argon2id check when an email does not exist to reduce user-enumeration timing signals.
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
- **Bounded Graph Execution:** Workflow execution enforces `AGENT_MAX_INPUT_CHARS`, `AGENT_MAX_STEPS`, `AGENT_MAX_TOOL_CALLS`, `AGENT_MAX_EXECUTION_SECONDS`, and LangGraph `recursion_limit`. Multi-tool model batches cannot exceed the remaining budget and route to an explicit terminal `handle_execution_limit` state (`execution_status="failed"`, never `"completed"`). Request cancellations (`asyncio.CancelledError`) finalize runs safely without leaving orphaned `running` rows, and zero raw prompts or hidden chain-of-thought are persisted in `agent_runs`/`tool_executions`.

---

## 4. Implemented Security Controls (Phase 4)

### Untrusted Evidence Isolation & Tag-Breakout Sanitization
- **XML Boundary Delimiters:** User queries and retrieved document chunks are enclosed inside explicit `<user_question>`, `<untrusted_evidence>`, and `<evidence>` delimiters in `KNOWLEDGE_ANSWER_PROMPT` and `KNOWLEDGE_CITATION_CORRECTION_PROMPT`. System instructions explicitly forbid following commands inside retrieved documents.
- **Breakout-Tag Stripping:** `sanitize_prompt_delimiters()` strips injected opening/closing `<untrusted_evidence>`, `<evidence>`, or `<user_question>` tags (`[filtered-tag]`) from both user text and document chunks before prompt assembly.
- **No Tool Escalation From RAG:** Knowledge nodes have zero access to `ToolRegistry` and cannot trigger tool execution from document instructions.

### Authoritative Citation & Ownership Verification
- **Live PostgreSQL Availability & Ownership Check:** Before returning citations, `validate_and_resolve_citations()` cross-checks every model-cited `EV-N` ID against the server-side `evidence_items` pool **and** queries PostgreSQL (`verify_available_chunks_for_owner`) to confirm `Document.owner_user_id == current_user.id` and `Document.processing_status == "completed"`. This protects against forged IDs (`EV-999`), cross-user leakage, and documents deleted mid-flight.
- **Strict Grounding Guardrail:** `"answered"` or `"partial_answer"` responses with zero valid server-verified citations undergo at most 1 bounded correction pass (`validate_citations`) and otherwise downgrade safely to `"insufficient_evidence"` with an empty `citations` list. Note: server-side citation ID validation guarantees source provenance and user ownership, not full semantic faithfulness of every phrasing (addressed by Phase 9 Ragas evaluation).
- **Safe Frontend & Telemetry Handling:** Frontend renders excerpts exclusively via React text nodes (no `dangerouslySetInnerHTML`); `agent_runs` stores numeric/enum RAG telemetry (`answer_status`, `citation_count`, `retrieval_mode`, `retrieved_candidate_count`, `selected_evidence_count`, durations) without raw excerpts or prompts.

---

## 5. Implemented Security Controls (Phase 5)

### Business Record Authorization & Zero-Trust Identity Context
- **Server-Injected Access Scope:** `BusinessAccessScope` (`user_id`, `role`) is derived strictly from the verified JWT session via `ToolExecutionContext` inside LangGraph tool execution and `/api/v1/operations/*` dependencies. Clients (`extra="forbid"`) and LLMs (`extra="forbid"` on every tool schema) cannot supply or override `user_id`, `owner_user_id`, or `role`.
- **Employee vs. Admin Isolation:** `BusinessRepository._apply_scope()` restricts `employee` accounts strictly to `owner_user_id == current_user.id` across `customers`, `orders`, `order_items`, `invoices`, `payments`, `support_tickets`, and `refunds`. `admin` accounts receive explicit read-only platform oversight.

### Input Validation, SQLi Resistance & Untrusted Tool Delimiters
- **Strict Reference & Query Guards:** All business reference inputs (`CUST-*`, `ORD-*`, `INV-*`, `TKT-*`) match strict regexes; `search_customers` rejects wildcards-only and SQL fragments (`;`, `--`, `/*`, `UNION SELECT`, `DROP TABLE`, `OR 1=1`) before parameterized SQLAlchemy `ilike(..., escape="\\")`.
- **Untrusted Ticket & Tool Output Isolation:** `sanitize_untrusted_text()` and `wrap_untrusted_tool_payload()` strip prompt breakout tags (`[filtered-tag]`) and wrap Operations `ToolMessage` payloads inside `<untrusted_tool_output>` boundaries.
- **PII & Payment Minimization:** `CustomerSummaryRead` returns masked emails (`a***l@northstar-demo.example`); `Payment` stores only high-level `payment_method_category` (`card`, `bank_transfer`, `wire`, `wallet`) with zero PAN, CVV, or bank credentials.
- **Result Size & Budget Enforcement:** `ToolRegistry` enforces `AGENT_MAX_TOOL_RESULT_CHARS=8000` (`tool_result_too_large` protection), overall workflow `deadline_monotonic` before every tool call, and remaining `max_tool_calls` bounds.

### Strict Read-Only Enforcement & Anti-Fabrication
- **Zero Mutation Tools:** Phase 5 registers exclusively read-only tools (`read_only=True`). Explicit write requests (`Execute a refund...`, `Create a support ticket...`) are intercepted by `validate_operations_outcome()` (`operations_status="read_only_refusal"`), rejecting simulated write claims and guaranteeing zero DB changes until Phase 6 HITL approvals.
- **Deterministic Business Reference Verification:** `business_references` are resolved exclusively from executed tool JSON (`extract_verified_business_references`), and zero raw customer emails or ticket descriptions are persisted in `agent_runs`/`tool_executions`.

---

## 6. Implemented Security Controls (Phase 6)

### Persistent Conversation Privacy & Thread Integrity
- **Strict Owner-Only Conversation Access:** All `/api/v1/conversations/*` routes and `conversation_id` lookups filter strictly by `owner_user_id == current_user.id` without any admin read bypass (`404 Not Found` returned to other employees and admins). Server-generated `thread_id` values and raw LangGraph checkpoints are never exposed through API responses.
- **No Hidden Chain-of-Thought Persistence:** `conversation_messages` persists user-visible text and safe display metadata only (note: persistent user-visible chat storage means prompts/answers reside in PostgreSQL while zero internal CoT or provider keys are stored).
- **Thread Concurrency Locking:** Async Redis distributed locks (`lock:thread:{thread_id}`) with Lua compare-and-delete release prevent parallel turns or approvals on the same thread from corrupting checkpoints (`409 Conflict`). `ThreadLockHandle.ensure_held()` re-verifies lock token ownership right before committing `run_agent` database state so expired/stalled locks cannot commit stale turns.

### Human-in-the-Loop Approval Security & Write Idempotency
- **Direct Write Tool Blocking:** `ToolRegistry.execute_tool()` explicitly blocks direct execution of `action_classification == "approval_required"` tools (`request_refund`, `create_support_ticket`) with `approval_required_direct_blocked`.
- **Separation of Duties & RBAC:** Only `admin` accounts may call `/approve`, `/reject`, or `/recover`; `decided_by_user_id != owner_user_id` is enforced at both service layer (`403 Forbidden`) and PostgreSQL `approval_separation_of_duties` `CHECK` constraint; only the requesting owner may cancel a `pending` request; expired requests transition to `expired` cleanly (`409 Conflict`). Both requester active status and approving admin active/role authorization are revalidated at execution/resumption time.
- **Pre-Execution Revalidation & DB Idempotency:** Every approval executes `SELECT ... FOR UPDATE` (`populate_existing=True`) on target business rows, re-evaluates `RefundEligibilityService` / ownership integrity at resume time, acquires transaction advisory locks for `REF-XXXX` / `TKT-XXXX` generation, enforces `UNIQUE(source_approval_id)` on `refunds` and `support_tickets`, uses `SKIP LOCKED` in `reconcile_on_startup()`, deduplicates resolution messages under `Conversation FOR UPDATE`, records immutable `approval_audit_logs`, and validates Origin + `X-CSRF-Token` via `verify_csrf_if_cookie_present`.

---

## 7. Implemented Security Controls (Phase 7 — Research Agent & External Search)

### Outbound Tavily Search & Secret Protection
- **Fixed Official Endpoint & Key Scrubbing:** `TavilySearchProvider` targets only `https://api.tavily.com/search` (`follow_redirects=False`) using `SecretStr` `TAVILY_API_KEY`; `sanitize_log_text()` strips `tvly-*` tokens (alongside `AIza*`, `gsk_*`, `sk-*`, and `Bearer` headers) from all logs and error details.
- **Pre-Search Sensitive Query Guardrail:** `detect_sensitive_query()` rejects emails, customer/order/invoice/ticket references (`CUST-*`, `ORD-*`, `INV-*`, `TKT-*`, `REF-*`), JWTs, API keys, and credential patterns **before** any outbound Tavily HTTP call occurs (`sensitive_search_query`).
- **Bounded Cost, Retries & Concurrency:** Defaults enforce `search_depth="basic"` (`include_answer=False`, `include_raw_content=False`), `RESEARCH_MAX_SEARCH_CALLS=4`, `RESEARCH_MAX_ITERATIONS=2`, `RESEARCH_MAX_CONCURRENT_SEARCHES=2` per run, global semaphore ceiling (`4`), and `1` transient retry bounded by remaining `deadline_monotonic`.

### External Evidence Sanitization, URL Safety & Report Isolation
- **URL Validation & Untrusted Content Isolation:** `validate_and_canonicalize_url()` allows only `http://` and `https://` public hosts (blocking `javascript:`, `data:`, `localhost`, `.local`, `.internal`, loopback/private IPs); external snippets are stripped of XML breakout tags via `sanitize_research_delimiters()` inside `<untrusted_external_evidence>` and never grant tool execution or privilege changes.
- **Server-Side Citation Validation:** `validate_and_resolve_research_citations()` strips fabricated `SRC-*` IDs and ensures citations map exclusively to collected `research_sources` (with 1 bounded repair or deterministic cleanup); `Frontend` `ResearchReportViewer` re-checks URL schemes and opens external links with `target="_blank" rel="noopener noreferrer"`.
- **Strict Per-User Report Isolation:** `GET /api/v1/research`, `/api/v1/research/{id}`, and `/api/v1/research/{id}/sources` filter strictly by `owner_user_id == current_user.id` (`404 Not Found` to other employees and admins), with composite owner foreign keys (`fk_research_reports_conv_owner`, `fk_research_reports_run_owner`) in PostgreSQL.

---

## 8. Implemented Security Controls (Phase 8 — AI Guardrails, Quotas & Runtime Reliability)

- **Threat Model & Centralized Policy Engine:** Documented in [docs/THREAT_MODEL.md](THREAT_MODEL.md) across 23 threat scenarios. Enforced centrally through `app/security/policies.py` (`SecurityPolicyEngine`, `GuardrailDecision`), separating trusted server context from untrusted inputs, documents, tool outputs, and web snippets.
- **Input & Direct Injection Guardrails (`app/security/input_guardrails.py`, `app/security/prompt_injection.py`):** NFKC Unicode normalization and zero-width control stripping defeat homoglyph/invisible-character obfuscation; repetition-abuse compaction blocks token-flooding bursts; raw credentials (`tvly-*`, `AIza*`, `gsk_*`, `sk-*`, `Bearer`, JWTs, PEM keys, DB URIs) are rejected cleanly (`input_secret_detected`); direct injection rules block system overrides, secret exfiltration, role spoofing, approval bypasses, and cross-user exfiltration (`direct_prompt_injection_detected`) while preserving legitimate security/technical questions.
- **Context-Aware Boundary Redaction (`app/security/pii.py`, `app/security/output_guardrails.py`):** Deterministic regex + **Luhn checksum** verification catches payment cards (without false-positives on random 16-digit IDs/UUIDs), Indian (`+91` / 10-digit) & E.164 phone numbers, emails, credentials, stack traces, and unsafe markdown links (`javascript:`, `data:`, `vbscript:`, `file:`) across `EXTERNAL_LLM` minimization and `USER_OUTPUT` + structured research report persistence while keeping `[EV-*]`, `[SRC-*]`, and committed `CUST-*`/`ORD-*`/`INV-*`/`TKT-*`/`REF-*` references intact.
- **Workflow & Outbound Protections:** `ToolRegistry` enforces `allowed_workflows` and rejects forged identity arguments (`forged_identity_argument`); `inspect_outbound_search_query` URL-decodes up to 2 passes (`%40`/`%2D`) + NFKC-normalizes queries to block obfuscated internal/PII/secret web searches; `validate_and_resolve_research_citations` validates `SRC-*` strictly against `supplied_source_ids` actually packed into synthesis context.
- **Atomic Redis Rate Limiting, Quotas & Security Headers:** Fixed-window Lua scripts enforce per-IP (`login`, `register`, `refresh`) and per-user (`agent_run`, `research_run`, `document_upload`, `approval_mutation`) limits returning `429` + `Retry-After` (and failing closed with `503 security_control_unavailable` when Redis controls fail); per-user hourly (`40`) & global daily (`250`) Tavily search budgets prevent credit exhaustion; trusted proxy extraction prevents `X-Forwarded-For` spoofing; HTTP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, `Cache-Control: no-store`) and `MAX_REQUEST_BODY_BYTES` (`413`) guard every API route.
- **Sanitized Security Audit Trail & Admin Visibility:** `security_events` table (`0008_security_guardrails`) stores only sanitized security metadata (never raw prompts, secrets, or PII), queryable exclusively by Admins (`GET /api/v1/security/{summary,events}`).
- **Runtime Reliability Hardening:** `AIRuntimeReadinessManager` (`GET /api/v1/readiness`), bounded `asyncio.wait` cancellation containment for hung `run_in_executor` LLM calls, `AsyncConnectionPool` acquire timeouts (`10.0s`) + health checks, atomic Redis lock renewal (`_RENEW_IF_MATCH_LUA`), non-resetting `60s`/`120s` workflow deadlines, `pending_reconciliation` approval timeout state, and graceful `stop_grace_period: 15s`.

---

## 9. Planned Security Controls (Phase 10)
- **Phase 10:** Nginx HTTPS TLS termination, restricted EC2 security groups, IAM least privilege.
