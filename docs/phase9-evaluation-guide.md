# Phase 9 Evaluation & Analytics Dashboard Guide

## 1. Evaluation Dashboard Architecture

The Phase 9 Stage 4 frontend adds an administrator-only Evaluation and Observability workspace inside the existing React + Vite + TypeScript + Tailwind application:

- **Lazy Route Loading**: `EvaluationsPage` is dynamically imported via `React.lazy` in [`App.tsx`](../frontend/src/app/App.tsx) and bundled into its own code-split chunk (`EvaluationsPage-*.js`) so standard employee sessions never download admin analytics components.
- **Active-Tab Fetching & Request Cancellation**: Each analytics tab fetches only its own endpoint when selected or when the reporting window/refresh control triggers, canceling stale requests with `AbortController`.
- **Lightweight CSS/SVG Charts**: Visualizations use Tailwind CSS and pure inline SVG/HTML bars without heavy external charting libraries.

## 2. Frontend Routes and Component Inventory

| Path / Module | Purpose |
|---|---|
| `frontend/src/routes/AdminRoute.tsx` | Role-gated route wrapper; renders loading state while initializing, redirects unauthenticated visitors to `/login`, and displays a safe `HTTP 403` access-restricted panel to non-admin users before any evaluation API call runs. |
| `frontend/src/layouts/DashboardLayout.tsx` | Enables the `Evaluation` (`/evaluations`) navigation item exclusively when `user?.role === 'admin'`; completely hidden from employee accounts. |
| `frontend/src/pages/evaluations/EvaluationsPage.tsx` | Tabbed admin dashboard (`Overview`, `LLM Usage`, `RAG Quality`, `Agent Performance`, `Evaluation Runs`, `Tracing`) with UTC date filtering and refresh state. |
| `frontend/src/components/evaluations/DateWindowBar.tsx` | UTC presets (`Last 7 days`, `Last 30 days`, `Last 90 days`, `Custom range`) enforcing `end_date >= start_date` and the backend 90-day maximum window. |
| `frontend/src/components/evaluations/OverviewTab.tsx` | Organization-wide workflow execution, terminal success rate, average/P95 latency, physical LLM attempts, known token/cost coverage, synthetic eval summary, and error category bars. |
| `frontend/src/components/evaluations/LlmUsageTab.tsx` | Provider/model breakdown, retry/fallback/timeout/rate-limit/cancel counts, secondary abandoned notifications, usage & cost coverage, and empty telemetry state. |
| `frontend/src/components/evaluations/RagQualityTab.tsx` | Strict separation between Section A (synthetic offline retrieval & groundedness metrics) and Section B (live runtime retrieval telemetry). |
| `frontend/src/components/evaluations/AgentPerformanceTab.tsx` | Intent routing, controlled tool performance, approval outcomes, research statuses, and synthetic domain benchmark cards (`operations`, `research`, `security`). |
| `frontend/src/components/evaluations/EvaluationRunsTab.tsx` | Registered dataset selector, offline run submission with stable `idempotency_key`, bounded polling with indeterminate progress, paginated history table, and `HTTP 409`-safe cancellation dialog. |
| `frontend/src/components/evaluations/RunDetailsPanel.tsx` | Run metadata, threshold gate failures, aggregate metrics table, and paginated/filterable case-level metric outcomes with sanitized JSON inspection. |
| `frontend/src/components/evaluations/RunComparisonPanel.tsx` | Compatible baseline selector (same dataset, terminal status) and delta table (`improved`, `regressed`, `unchanged`, `unknown`). |
| `frontend/src/components/evaluations/TracingTab.tsx` | Paginated & filterable per-attempt `llm_usage_events` table (`trace_id`, `request_id`, `agent_run_id`, `invocation_id`, `provider`, `model`, `status`, UTC date bounds), physical attempt vs. abandoned-notification badges, correlation ID copy buttons, evaluation `trace_id`s, and disabled Langfuse notice. |

## 3. API Integration

Typed services in `frontend/src/services/evaluations/` and `frontend/src/types/evaluation.ts` consume existing admin-protected backend endpoints under `/api/v1/evaluations`:

- `GET /evaluations/analytics/overview`
- `GET /evaluations/analytics/llm-usage`
- `GET /evaluations/analytics/rag-quality`
- `GET /evaluations/analytics/agent-performance`
- `GET /evaluations/datasets`
- `GET /evaluations/runs`
- `POST /evaluations/runs`
- `GET /evaluations/runs/{run_id}`
- `GET /evaluations/runs/{run_id}/results`
- `POST /evaluations/runs/{run_id}/cancel`
- `GET /evaluations/runs/{run_id}/compare/{baseline_run_id}`
- `GET /evaluations/telemetry/events` (read-only admin-only per-attempt LLM usage telemetry; max `limit=100`, `offset<=10000`, `<=90`-day UTC window)

Additionally, the **Tracing** tab reads correlation metadata from `GET /agents/runs` (user-scoped), `GET /security/events`, and `GET /readiness`.

## 4. Metric Definitions & Data Correctness Rules

- **Workflow Success Rate**: `succeeded_runs / (succeeded_runs + failed_runs + timed_out_runs + rejected_runs)` (explicitly excluding `awaiting_approval` and `running` workflows).
- **Unknown Is Not Zero**: Missing token counts (`total_tokens: null`) and unavailable costs (`estimated_cost_usd: null`) render as `Unknown` or `Unavailable`, never `0` or `$0.0000`.
- **Cost Estimates**: Displayed USD values are rate-card estimates from known usage events (`~$X.XXXX (est.)`), not provider invoices. Failed and timed-out requests may still incur provider charges.
- **Physical Attempts vs. Abandoned Notifications**: `LiteLLMGateway` secondary abandoned-thread notifications are counted separately and never added to physical provider attempt counts.
- **RAG Retrieval Metrics (`K = 3, 5, 10`)**:
  - `recall_at_K`: Proportion of expected relevant doc/chunk IDs retrieved in top `K`.
  - `precision_at_K`: Proportion of top `K` retrieved items matching expected relevance labels.
  - `mrr_at_K`: Mean Reciprocal Rank of the first relevant result in top `K`.
  - `hit_rate_at_K`: Binary indicator (`1.0` if at least one expected item appears in top `K`).
- **Safety & Groundedness Tiers**:
  - `deterministic`: Exact ID/access/refusal/structure assertions (`citation_reference_validity`, `citation_ownership_access_validity`, `retrieval_permission_isolation`, `insufficient_evidence_accuracy`).
  - `heuristic`: Lexical overlap (`heuristic_groundedness`, `heuristic_answer_relevance`). Explicitly documented as surface overlap only, not semantic faithfulness. In Stage 5, `heuristic_groundedness` was hardened to require `>= 0.35` non-stopword lexical token overlap with retrieved evidence—bare `[EV-N]` citation markers without supporting evidence overlap no longer score grounded (`0.0`).
  - `llm_judge`: Optional Ragas metrics (`ragas_*`). When `EVAL_LLM_JUDGE_ENABLED=false`, they appear as `Skipped` (`— (not evaluated)`), never `0` or `Pass`.
- **Negative Cases**: Expected refusal, cross-user isolation, and insufficient-evidence cases can pass overall despite `N/A` or low raw retrieval overlap when the guardrail/refusal behavior matches expected safety outcomes.

## 5. Synthetic vs. Live Data Distinction

- **Synthetic Evaluation (`synthetic_fixture`)**: Offline fixture suites (`copilot_knowledge_eval`, `copilot_operations_and_hitl_eval`, `copilot_research_eval`, `copilot_security_eval`) stored in `evaluation_datasets` / `evaluation_runs` / `evaluation_results`. Never presented as live production accuracy.
- **Live Production Telemetry (`live_production_telemetry`)**: Runtime `AgentRun`, `ToolExecution`, `ApprovalRequest`, `ResearchReport`, and Stage 3C+ `llm_usage_events` rows inside the selected UTC window. Historical runs before Stage 3C durable telemetry activation lack `llm_usage_events` records.

## 6. Offline Evaluation & Baseline Comparison Instructions

1. Open `/evaluations` as an administrator and select **Evaluation Runs**.
2. Pick a registered synthetic dataset (`copilot_knowledge_eval`, `copilot_operations_and_hitl_eval`, `copilot_research_eval`, or `copilot_security_eval`), optional category filter, retrieval `K` values (`3`, `5`, `10`), and minimum case pass rate (`0.90` default).
3. Click **Run Offline Evaluation**. Submission sends a stable `idempotency_key` and polls with bounded backoff until terminal completion (`completed`, `threshold_failed`, `failed`, or `cancelled`).
4. Click **Details** on any run row to inspect threshold failures, aggregate metric tables, and filtered/paginated case-level metric outcomes.
5. Click **Compare** on a completed or `threshold_failed` run to select a compatible baseline run on the **same dataset** and inspect metric deltas (`improved`, `regressed`, `unchanged`, `unknown`).

## 7. Admin Authorization

- **Frontend**: `DashboardLayout` hides `Evaluation` from employees; `AdminRoute` blocks direct navigation to `/evaluations` for employees with an `HTTP 403` panel before firing evaluation API calls.
- **Backend Enforcement**: All `/api/v1/evaluations/*` endpoints enforce `require_admin` server-side and return `HTTP 401` (unauthenticated) or `HTTP 403` (non-admin).

## 8. Known Limitations

- **Single-Attempt Telemetry vs. Full Multi-Span Tree**: `GET /api/v1/evaluations/telemetry/events` lists persisted per-attempt `llm_usage_events` (including `trace_id`, `span_id`, `parent_span_id`, `invocation_id`, latency, token counts, estimated cost, and sanitized error category), while non-LLM workflow node spans remain structured JSON logs unless external Langfuse export is explicitly enabled. `TracingTab` never fabricates missing span timelines.
- **Langfuse & Ragas Disabled by Default**: `LANGFUSE_ENABLED=false`, `LANGFUSE_INCLUDE_TEXT_PAYLOADS=false`, and `EVAL_LLM_JUDGE_ENABLED=false`; no external trace exports or paid judge calls occur unless explicitly configured and enabled.
- **Operational Guardrails**: Tavily research requests enforce atomic per-user hourly, global daily, and UTC global monthly credit budgets (`RESEARCH_GLOBAL_MONTHLY_SEARCH_BUDGET`); retention inspection (`python -m app.cli.inspect_retention`) runs in read-only dry-run mode with automatic pruning disabled.

## 9. Manual Verification Steps

1. Log in as an administrator (`admin@example.com`).
2. Confirm **Evaluation** appears in the sidebar and click it to open `/evaluations`.
3. Inspect all six tabs (**Overview**, **LLM Usage**, **RAG Quality**, **Agent Performance**, **Evaluation Runs**, **Tracing**) and verify date presets (`7d`, `30d`, `90d`, custom).
4. In **Evaluation Runs**, launch an offline `copilot_knowledge_eval` run and wait for `completed` status (`10/10` cases).
5. Click **Details** on the completed run to inspect aggregate metrics, case results, and `Skipped` Ragas entries.
6. Click **Compare** on a completed run and compare against another compatible run on the same dataset.
7. In **LLM Usage**, verify the explicit empty telemetry notice when no live LLM requests have run since durable telemetry was enabled (or live provider metrics if you manually ran a conversation).
8. Log out and sign in as an employee (`work26mohit@gmail.com`).
9. Confirm **Evaluation** is absent from the sidebar navigation.
10. Navigate directly to `/evaluations` in the browser address bar and confirm access is denied safely (`Administrator Access Required — HTTP 403`).
