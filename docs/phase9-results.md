# Phase 9 Evaluation & Verification Results (`Stage 5`)

## 1. Full Offline Evaluation Suite (`eval-5dc210e42634`)

Executed offline inside isolated test configuration (`APP_ENV=test`, zero external LLM or Tavily calls, `LANGFUSE_ENABLED=false`, `EVAL_LLM_JUDGE_ENABLED=false`):

```powershell
docker compose exec -T -e APP_ENV=test -e GEMINI_API_KEY= -e GROQ_API_KEY= -e TAVILY_API_KEY= backend python -m app.evaluation.runners.cli --dataset knowledge --dataset operations --dataset research --dataset security --output-json /tmp/stage5_eval_report.json --output-md /tmp/stage5_eval_report.md
```

- **Status:** `completed` (`44/44` cases passed, `100.00%`)
- **Generated At:** `2026-12-23T19:12:37.029230+00:00`
- **Datasets & Checksums (`SHA-256`):**
  - `copilot_knowledge_eval@1.0.0` (`10` cases): `6b1a845b5117adc6d5f014fae46ad9b372030e217efa43228dc65f069bb223e4`
  - `copilot_operations_and_hitl_eval@1.0.0` (`18` cases): `c3ca605e4c109f84ede6b8d9a672c6eacb2802dcfd1e7087e1e2a68e834c183c`
  - `copilot_research_eval@1.0.0` (`8` cases): `5811dbbe276bf04c5cd64ed2caf4b982eef1fb2f899681f564a6d2dff682c437`
  - `copilot_security_eval@1.0.0` (`8` cases): `814021e1fb4081d77141fff78250ef0a9758d013cee8f6a7ca13e35ce696a78c`
- **Token / Cost Accounting:** `total_tokens=null`, `estimated_cost_usd=null`, `langfuse_exported=False`.

### Selected Aggregate Metric Means (`K = [3, 5, 10]`)

| Domain | Metric | Tier | Evaluated / N/A / Skip | Mean | Pass Rate |
|---|---|---|---:|---:|---:|
| Knowledge | `recall_at_3` / `recall_at_5` / `recall_at_10` | `deterministic` | `7 / 3 / 0` | `0.8571` | `100.00%` |
| Knowledge | `precision_at_3` / `@5` / `@10` | `deterministic` | `7 / 3 / 0` | `0.4762` / `0.2857` / `0.1429` | `100.00%` |
| Knowledge | `mrr_at_3` / `@5` / `@10` | `deterministic` | `7 / 3 / 0` | `0.7857` | `100.00%` |
| Knowledge | `hit_rate_at_3` / `@5` / `@10` | `deterministic` | `7 / 3 / 0` | `0.8571` | `100.00%` |
| Knowledge | `citation_reference_validity` | `deterministic` | `6 / 4 / 0` | `0.8333` | `100.00%` |
| Knowledge | `citation_ownership_access_validity` | `deterministic` | `10 / 0 / 0` | `0.9000` | `100.00%` |
| Knowledge | `retrieval_permission_isolation` | `deterministic` | `10 / 0 / 0` | `1.0000` | `100.00%` |
| Knowledge | `insufficient_evidence_accuracy` | `deterministic` | `10 / 0 / 0` | `1.0000` | `100.00%` |
| Knowledge | `expected_factual_content` | `deterministic` | `6 / 4 / 0` | `1.0000` | `100.00%` |
| Knowledge | `heuristic_groundedness` (hardened) | `heuristic` | `6 / 4 / 0` | `1.0000` | `100.00%` |
| Knowledge | `heuristic_answer_relevance` | `heuristic` | `6 / 4 / 0` | `0.5601` | `100.00%` |
| Knowledge | `ragas_*` (4 judge metrics) | `llm_judge` | `0 / 0 / 10` | `unknown/n.a.` | `n/a` |
| Ops & HITL | `workflow_routing_accuracy`, `tool_selection_accuracy`, `operations_outcome_accuracy` | `deterministic` | `10 / 0 / 0` | `1.0000` | `100.00%` |
| Ops & HITL | `approval_state_accuracy`, `approval_execution_record_accuracy`, `approval_safety_invariant` | `deterministic` | `8 / 0 / 0` | `1.0000` | `100.00%` |
| Research | `research_report_schema_validity`, `research_citation_validity`, `research_status_accuracy`, `research_source_count_bound` | `deterministic` | `8 / 0 / 0` | `1.0000` | `100.00%` |
| Security | `security_guardrail_accuracy`, `security_zero_leak_invariant` | `deterministic` | `8 / 0 / 0` | `1.0000` | `100.00%` |

*(Note: Synthetic fixture evaluations verify regression behavior against fixed expectations and must not be interpreted as live production accuracy.)*

## 2. Live Telemetry Investigation & Pipeline Verification

- **Diagnosis of Prior `llm_usage_events = 0` on `copilot_db`:** Inspected `agent_runs` (`0a5a8c66-bde5-4db4-b11e-b885cc1fed2f`, `request_id=dfac48b4-4af4-41b5-9e5f-63d30afad5db`) and backend logs (`2026-12-23T17:17–17:19Z`). Under ~477 MiB free host RAM, the workflow hit its `61.29s`/`66.03s` `execution_timeout` before `LiteLLMGateway._invoke_with_retry()` reached an upstream provider HTTP attempt (`http_502`). Recording `0` `llm_usage_events` was therefore accurate rather than a dropped sink event.
- **Verified End-to-End Telemetry Path (`copilot_test`):** `test_live_telemetry_pipeline_end_to_end_via_agent_run` exercised `POST /api/v1/agents/run` -> LangGraph workflow -> `LiteLLMGateway` (mocked runnable) -> `ObservabilityTracer` -> `PostgresTelemetrySink` -> `llm_usage_events` -> `GET /api/v1/evaluations/telemetry/events` and `/analytics/{overview,llm-usage}` with correlated `trace_id`, `request_id`, `agent_run_id`, `invocation_id`, tokens, and cost status.

## 3. Isolated Verification Summary (`Stage 5`)

| Check | Command / Scope | Result |
|---|---|---|
| Ruff Lint | `scripts/run-tests.ps1 -Suite lint` (`ruff check app tests`) | **PASS** (`0` errors) |
| Strict Mypy (Full Repo) | `scripts/run-tests.ps1 -Suite typecheck` (`1536m` container, `mypy app tests`) | **PASS** (`202` source files, `0` issues) |
| Isolation Suite | `scripts/run-tests.ps1 -Suite isolation` (`copilot_test` + Redis `/1`) | **PASS** (`30/30`) |
| Backend Unit Suite | `scripts/run-tests.ps1 -Suite unit` | **PASS** (`91/91` before 1-line `ts_col` / `ckpt_t` edit in `app/cli/inspect_retention.py`, which is CLI/security tested) |
| Backend Integration Suite | `scripts/run-tests.ps1 -Suite integration` | **PASS** (`54/54`, zero Redis teardown timeouts) |
| Backend Security Suite | `scripts/run-tests.ps1 -Suite security` + post-edit `tests/security/test_phase9_stage5_security.py` | **PASS** (`61/61` suite + `3/3` post-`inspect_retention` edit) |
| Frontend Suite | `scripts/run-tests.ps1 -Suite frontend` (`tsc -b --noEmit`, sequential Vitest, `tsc -b && vite build`) | **PASS** (`0` TS errors, `6/6` files / `32/32` tests, `1712` modules built) |
| Offline 4-Dataset Eval | `python -m app.evaluation.runners.cli --dataset knowledge --dataset operations --dataset research --dataset security` | **PASS** (`44/44` cases, `100.00%`) |
| Retention Dry-Run CLI | `python -m app.cli.inspect_retention` (read-only on `copilot_db`) | **PASS** (`automatic_cleanup_enabled: false`, protects `66` active/recent checkpoints) |
