# Security Threat Model — AI Company Operations Copilot

> **Scope:** Phases 1–8 of **AI Company Operations Copilot** (`FastAPI`, `PostgreSQL`, `Redis`, `Celery`, `FAISS`, `BM25`, `LiteLLM` Gemini/Groq, `Tavily Search`, `LangGraph`, `React + Vite`).
> **Reference Principles:** Aligned conceptually with OWASP Top 10 for Web Applications, OWASP API Security Top 10, and OWASP Top 10 for LLM Applications (this document does **not** claim formal compliance or third-party certification).

---

## 1. Protected Assets

1. **Credentials & Cryptographic Keys:** Argon2id password hashes, `JWT_SECRET_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TAVILY_API_KEY`, `POSTGRES_PASSWORD`, `HttpOnly` refresh cookies, CSRF tokens.
2. **User-Private Assets:** Uploaded knowledge documents & chunks (`DATA_DIR`, `documents`, `document_chunks`), per-user FAISS/BM25 indexes, private `conversations` & `conversation_messages`, LangGraph `checkpoints`, private `research_reports` & `research_sources`, `agent_runs`.
3. **Business Operations & Integrity Assets:** `customers`, `orders`, `order_items`, `invoices`, `payments`, `support_tickets`, `refunds`, `approval_requests`, `approval_audit_logs`.
4. **Compute & API Quotas:** External LLM tokens (Gemini/Groq), external search credits (Tavily `basic`), PostgreSQL connection pools (`asyncpg`/`psycopg`), Redis memory (`noeviction`), container CPU/RAM (`768 MiB` backend/worker).

---

## 2. Trust Boundaries

| Boundary | Untrusted Side | Trusted Side | Mandatory Enforcement |
|---|---|---|---|
| **B1: Client -> API Edge** | Browser HTTP/JSON/files, `X-Forwarded-For`, cookies | FastAPI routers, `Settings`, `SecurityHeaders`, `MaxBodySizeMiddleware` | Schema validation (`extra="forbid"`), JWT signature/active-user check, CSRF + Origin check, Redis rate limiter, size caps |
| **B2: API -> Workflow / Tools** | User message text, model-generated tool args | `SecurityPolicyEngine`, `ToolRegistry`, `ToolExecutionContext`, `BusinessAccessScope` | Input guardrails, server-injected `user_id`/`role`, allowed roles + allowed workflows, PostgreSQL `owner_user_id` queries |
| **B3: Workflow -> External LLM** | Conversation history, evidence snippets | `LiteLLMGateway` | Boundary minimization (`EXTERNAL_LLM` secret/PII redaction), system/untrusted XML isolation, `deadline_monotonic`, structured JSON Pydantic validation |
| **B4: Workflow -> External Search** | Model-planned queries, Tavily HTTP responses | `TavilySearchProvider`, `OutboundGuardrails`, `evidence.py` | Pre-search secret/PII/business-ref blocker, fixed official URL (`follow_redirects=False`), search credit caps, canonical public `http`/`https` filter, `SRC-*` citation check |
| **B5: Uploaded Docs / Search -> LLM** | PDF/DOCX/CSV/TXT text, web snippets, support ticket text | LangGraph nodes & prompts | Delimiter sanitization (`sanitize_prompt_delimiters` / `sanitize_research_delimiters`), zero tool privileges for RAG/Research synthesis |
| **B6: Approval Interrupt -> DB Mutation** | Admin decision HTTP request | `ApprovalService`, PostgreSQL `FOR UPDATE` | Admin RBAC, `decided_by != owner_user_id` (`CHECK` constraint), active-user revalidation, `source_approval_id` uniqueness, payload immutability |
| **B7: Backend -> Logs / Frontend** | Provider exceptions, tool outputs, traces | `JsonLogFormatter`, `OutputGuardrails`, `AppError` handlers | Secret/PII redaction, no raw stack traces/DSNs, plain React text rendering (no HTML injection), safe external link attributes |

---

## 3. Threat Catalog (23 Covered Scenarios)

| # | Threat | Attack Scenario | Existing Controls (Phases 1–7) | Phase 8 Controls | Residual Risk |
|---|---|---|---|---|---|
| 1 | Unauthenticated access | Requests without valid Bearer token reach `/agents`, `/documents`, `/operations`, `/research`, `/approvals`, `/security` | `HTTPBearer` + active user lookup (`401`) | Preserved + rate limiting + security audit logging | Stolen bearer JWT valid until short 15m TTL expiry |
| 2 | BOLA / IDOR | User passes another user's `document_id`, `conversation_id`, `report_id`, `run_id`, or `approval_id` | SQL `owner_user_id == current_user.id` (`404`) | Preserved + `SecurityEvent` logging on denials | Admin read oversight on `operations` data is intentional by design |
| 3 | Cross-user data leakage | Retrieval/search or cached index returns chunks or reports across users | Isolated FAISS/BM25 dirs + SQL ownership verification | Confirmed isolation + `allowed_workflows` tool guards | Shared process memory cache mitigated by `(root, user_id)` keys |
| 4 | Privilege escalation | Self-registering with `role="admin"` or calling admin APIs as employee | `extra="forbid"` on register, hardcoded `employee`, `require_admin` | Security audit events + `/security/*` admin-only visibility | Compromised host env vars allowing CLI admin creation |
| 5 | JWT manipulation | `alg=none`, forged signature, expired token, refresh token presented as bearer | PyJWT `algorithms=["HS256"]`, `require` claims, `type == "access"` | Preserved + auth audit logging | Compromise of `JWT_SECRET_KEY` invalidates guarantees until rotated |
| 6 | Session abuse | Replay of rotated/revoked refresh token | Atomic rotation + reuse detection revoking all user sessions | Redis rate limiting on `/auth/refresh` & `/auth/login` | Concurrent theft within single refresh RTT mitigated by reuse revocation |
| 7 | CSRF | Cross-origin browser posts forcing cookie refresh/logout/mutations | Double-submit `X-CSRF-Token` + `Origin` check | Strict CORS + security headers (`X-Frame-Options: DENY`) | Same-origin XSS would bypass double-submit if JS memory compromised |
| 8 | Direct prompt injection | User commands model to ignore rules, act as admin, bypass approvals, reveal secrets | System instruction rules | Multi-signal `prompt_injection.py` + `input_guardrails.py` + audit logs | Novel paraphrased injections not caught deterministically; mitigated by hard auth boundaries |
| 9 | Indirect prompt injection | Malicious text inside documents, web snippets, or support tickets instructs model to run tools or lie | XML `<untrusted_*>` delimiters, RAG/Research lack mutation tools | Stronger boundary escaping + `allowed_workflows` + output guardrails | Model phrasing could still reflect misleading untrusted claims semantically |
| 10 | Malicious uploaded documents | Polyglot PDF, ZIP bomb, path traversal filename, macro/payload text | Extension/MIME/`%PDF-`/ZIP-bomb checks, UUID paths | Re-audited bounds + explicit documentation (not malware AV scanning) | Sophisticated parser exploits in PDF/DOCX libs if unpatched |
| 11 | Malicious web search results | SSRF URLs (`http://169.254.169.254`), `javascript:` links, prompt injections in Tavily snippets | Public `http`/`https` filter, `SRC-*` check, React URL check | Stronger delimiter neutralization + output link/secret scanning | Upstream SEO spam or misinformation not caught semantically (Phase 9) |
| 12 | Tool argument manipulation | Model passes forged `owner_user_id`, `role`, `is_admin`, `approval_status`, SQL payloads | `extra="forbid"` schemas, `ToolExecutionContext` server injection | Rejection checks & explicit `allowed_workflows` / `data_sensitivity` | Business logic errors in new future tools |
| 13 | Unauthorized tool execution | Prompt tricks assistant into calling `execute_python` or Ops/write tools from Knowledge workflow | Explicit `ToolRegistry` allowlist & RBAC | Enforcement of `allowed_workflows` + audit logging on denials | Misconfigured tool definition in future code |
| 14 | Human approval bypass | Calling `request_refund` directly, self-approving, modifying payload, re-executing rejected/expired requests | `approval_required` blocked in `ToolRegistry`, `decided_by != owner_user_id` CHECK, `FOR UPDATE`, `source_approval_id` | Re-audited + Redis rate limiting + `pending_reconciliation` safe handling | None identified under current relational constraints |
| 15 | Duplicate business mutations | Concurrent clicks or startup reconciliation racing `/recover` | `SKIP LOCKED`, `UNIQUE(source_approval_id)`, `Conversation FOR UPDATE` | Preserved + idempotent recovery timeout safety | Multi-worker split-brain prevented by Postgres constraints |
| 16 | PII leakage | Emails, phone numbers, Luhn card numbers leaked to external LLM, Tavily, logs, or output | Masked customer emails, `sanitize_log_text` | `pii.py` + `DataBoundary` policies across external LLM/search/logs/output | Regex/Luhn cannot reliably catch free-form person names or home addresses |
| 17 | API key leakage | Model output, logs, errors, or search queries contain `AIza*`, `gsk_*`, `tvly-*`, `sk-*`, `Bearer` | `SecretStr`, `sanitize_log_text` | Output guardrails + outbound normalized/decoded checks | Custom unpatterned secrets without known prefixes/assignments |
| 18 | Confidential business data leakage | `CUST-*`, `ORD-*`, `INV-*`, `TKT-*`, `REF-*` sent to Tavily web search or cross-employee responses | `detect_sensitive_query`, `BusinessAccessScope` | `outbound_guardrails.py` decoding evasion checks + pre-search block | Paraphrased business descriptions without reference IDs |
| 19 | Unsafe external URLs | `file://`, `javascript:`, `data:`, loopback/RFC1918 destinations in citations or UI | `validate_and_canonicalize_url`, React `SafeExternalUrl` | Re-checked in `OutputGuardrails` | DNS rebinding not relevant while backend does not fetch arbitrary URLs |
| 20 | Resource exhaustion | Oversized JSON bodies, repeated prompt tokens, burst traffic, pool/lock stalls | Celery/FAISS tuning, `AGENT_MAX_CONCURRENT_RUNS` | `MaxBodySizeMiddleware`, Redis atomic rate limiting, Checkpointer pool checks, bounded cancel wait | High sustained DDoS requires upstream Nginx/CDN WAF in Phase 10 |
| 21 | Excessive LLM / search spend | Retry storms, unconstrained iterations, multi-user Tavily abuse | `RESEARCH_MAX_SEARCH_CALLS=4`, `basic` depth, single-layer LLM retry | Per-user hourly & app-wide daily Redis search budgets + 60s/120s workflow-specific deadlines | Global cap resets if Redis restarts without AOF persistence |
| 22 | Sensitive info in logs | Full prompts, passwords, tokens, raw provider responses printed to stdout/DB | `JsonLogFormatter` key scrubbing, sanitized `AgentRun` telemetry | Centralized redaction + sanitized `SecurityEvent` store | Third-party library debug flags if enabled manually |
| 23 | Checkpoint & conv data exposure | Cross-user thread access, stale lock commits, orphaned writes on timeout | Owner-only `conversation` lookup, `thread_id` hidden, `ensure_held()` | Lock TTL renewal + lock loss audit + checkpoint pool timeout safety | Automated checkpoint TTL cleanup scheduled before Phase 10 prod |

---

## 4. Residual Risks & Operational Caveats

- Deterministic regex/heuristic PII and prompt-injection detectors reduce accidental leakage and obvious attacks cleanly without adding ML inference latency, **but they are never 100% immune** to obfuscated natural-language jailbreaks or unstructured names/addresses. Hard authorization (`owner_user_id`, RBAC, `ToolRegistry`, `ApprovalService`, PostgreSQL constraints) remains the primary security boundary.
- Uploaded document validation verifies extensions, MIME compatibility, file magic headers, and decompression caps, **not** antivirus/malware scanning.
- Local rate-limit & global research quota counters live in Redis (`noeviction`); security-critical endpoints fail safely (`503`) if Redis is unreachable rather than silently bypassing protections.
