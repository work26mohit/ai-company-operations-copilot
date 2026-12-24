export type EvalCategory = 'knowledge' | 'operations' | 'research' | 'security'

export type EvalRunStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'threshold_failed'
  | 'failed'
  | 'cancelled'

export type MetricTier = 'deterministic' | 'heuristic' | 'llm_judge'

export type MetricStatus =
  | 'evaluated'
  | 'not_applicable'
  | 'unknown'
  | 'skipped'
  | 'error'

export type EvaluationTabKey =
  | 'overview'
  | 'llm-usage'
  | 'rag-quality'
  | 'agent-performance'
  | 'runs'
  | 'tracing'

export interface AnalyticsDateWindowParams {
  start_date?: string
  end_date?: string
}

export interface EvaluationDatasetRead {
  id: string
  name: string
  version: string
  category: string
  description: string
  checksum_sha256: string
  case_count: number
  is_synthetic: boolean
  created_at: string
}

export interface EvaluationDatasetListResponse {
  items: EvaluationDatasetRead[]
  total: number
  data_origin: 'synthetic_fixture' | string
}

export interface AggregateMetricSummary {
  metric_name: string
  tier: MetricTier
  evaluated_count: number
  not_applicable_count: number
  unknown_count: number
  skipped_count: number
  mean_value: number | null
  min_value: number | null
  max_value: number | null
  pass_rate: number | null
  threshold: number | null
  threshold_passed: boolean | null
}

export interface EvaluationRunCreateRequest {
  dataset_name: string
  dataset_version?: string | null
  category?: EvalCategory | null
  k_values?: number[]
  min_case_pass_rate?: number
  baseline_run_id?: string | null
  idempotency_key?: string | null
  execute_async?: boolean
}

export interface EvaluationRunRead {
  id: string
  run_identifier: string
  dataset_id: string
  dataset_name: string | null
  dataset_version: string
  triggered_by_user_id: string | null
  idempotency_key: string | null
  status: EvalRunStatus
  eval_mode: string
  data_origin: string
  code_revision: string | null
  model_configuration: Record<string, unknown>
  k_values: number[]
  summary_metrics: AggregateMetricSummary[]
  total_cases: number
  passed_cases: number
  failed_cases: number
  case_pass_rate: number | null
  total_tokens: number | null
  estimated_cost_usd: number | null
  threshold_failures: string[]
  error_summary: string | null
  baseline_run_id: string | null
  trace_id: string | null
  langfuse_exported: boolean
  started_at: string | null
  completed_at: string | null
  created_at: string
}

export interface EvaluationRunListResponse {
  items: EvaluationRunRead[]
  total: number
  limit: number
  offset: number
}

export interface EvaluationResultRead {
  id: string
  evaluation_run_id: string
  evaluation_case_id: string
  case_identifier: string
  category: string
  subcategory: string
  metric_name: string
  metric_tier: MetricTier | string
  metric_status: MetricStatus | string
  metric_value: number | null
  pass_fail: boolean | null
  threshold: number | null
  duration_ms: number
  details_json: Record<string, unknown>
  created_at: string
}

export interface EvaluationResultListResponse {
  items: EvaluationResultRead[]
  total: number
  limit: number
  offset: number
  evaluation_run_id: string
  data_origin: string
}

export interface BaselineDeltaItem {
  metric_name: string
  baseline_mean: number | null
  current_mean: number | null
  delta: number | null
  status: 'improved' | 'regressed' | 'unchanged' | 'unknown'
}

export interface EvaluationComparisonResponse {
  current_run_id: string
  baseline_run_id: string
  dataset_name: string
  current_dataset_version: string
  baseline_dataset_version: string
  current_case_pass_rate: number | null
  baseline_case_pass_rate: number | null
  pass_rate_delta: number | null
  metric_deltas: BaselineDeltaItem[]
  regressions: string[]
  data_origin: 'synthetic_fixture' | string
}

export interface ErrorCategoryCount {
  error_category: string
  count: number
}

export interface OverviewAnalyticsResponse {
  window_start: string
  window_end: string
  live_data_origin: 'live_production_telemetry' | string
  eval_data_origin: 'synthetic_fixture' | string
  total_runs: number
  succeeded_runs: number
  failed_runs: number
  timed_out_runs: number
  rejected_runs: number
  awaiting_approval_runs: number
  running_runs: number
  success_rate_denominator: number
  workflow_success_rate: number | null
  avg_latency_ms: number | null
  p95_latency_ms: number | null
  total_counted_llm_attempts: number
  physical_llm_attempts: number
  secondary_abandoned_notifications: number
  known_input_tokens: number | null
  known_output_tokens: number | null
  known_total_tokens: number | null
  unknown_token_event_count: number
  known_cost_usd: number | null
  known_cost_event_count: number
  unknown_cost_event_count: number
  known_cost_coverage_rate: number | null
  total_eval_runs: number
  completed_eval_runs: number
  failed_eval_runs: number
  latest_eval_pass_rate: number | null
  error_categories: ErrorCategoryCount[]
}

export interface ProviderModelUsageItem {
  provider: string
  model: string
  physical_attempts: number
  total_attempts: number
  counted_attempts: number
  succeeded_attempts: number
  failed_attempts: number
  retry_attempts: number
  fallback_attempts: number
  timeout_attempts: number
  rate_limited_attempts: number
  cancelled_attempts: number
  secondary_abandoned_notifications: number
  abandoned_attempts: number
  provider_error_attempts: number
  avg_latency_ms: number | null
  p95_latency_ms: number | null
  known_input_tokens: number | null
  known_output_tokens: number | null
  known_total_tokens: number | null
  known_usage_attempts: number
  unknown_token_attempts: number
  known_cost_usd: number | null
  known_cost_attempts: number
  unknown_cost_attempts: number
  known_cost_coverage_rate: number | null
}

export interface LLMUsageAnalyticsResponse {
  window_start: string
  window_end: string
  data_origin: 'live_production_telemetry' | string
  physical_attempts: number
  total_attempts: number
  counted_attempts: number
  succeeded_count: number
  failed_count: number
  retry_count: number
  fallback_count: number
  timeout_count: number
  rate_limited_count: number
  cancelled_count: number
  secondary_abandoned_notifications: number
  abandoned_count: number
  provider_error_count: number
  known_total_tokens: number | null
  known_usage_attempts: number
  unknown_token_attempts: number
  known_usage_coverage_rate: number | null
  known_cost_usd: number | null
  known_cost_attempts: number
  known_cost_coverage_rate: number | null
  unknown_cost_attempts: number
  by_provider_model: ProviderModelUsageItem[]
}

export interface SyntheticEvalSummaryBlock {
  data_origin: 'synthetic_fixture' | string
  run_id: string | null
  dataset_name: string | null
  dataset_version: string | null
  status: string | null
  case_pass_rate: number | null
  completed_at: string | null
  metrics: AggregateMetricSummary[]
}

export interface LiveKnowledgeTelemetryBlock {
  data_origin: 'live_production_telemetry' | string
  total_knowledge_runs: number
  avg_retrieval_duration_ms: number | null
  avg_retrieved_candidates: number | null
  avg_selected_evidence: number | null
  avg_citations: number | null
  answer_status_counts: Record<string, number>
}

export interface RAGQualityAnalyticsResponse {
  window_start: string
  window_end: string
  synthetic_evaluation: SyntheticEvalSummaryBlock
  live_runtime_retrieval: LiveKnowledgeTelemetryBlock
}

export interface IntentPerformanceItem {
  detected_intent: string
  total_runs: number
  succeeded_runs: number
  failed_runs: number
  timed_out_runs: number
  success_rate: number | null
  avg_duration_ms: number | null
}

export interface ToolPerformanceItem {
  tool_name: string
  total_calls: number
  succeeded_calls: number
  failed_calls: number
  success_rate: number | null
  avg_duration_ms: number | null
  error_categories: ErrorCategoryCount[]
}

export interface AgentPerformanceAnalyticsResponse {
  window_start: string
  window_end: string
  data_origin: 'live_production_telemetry' | string
  by_intent: IntentPerformanceItem[]
  tool_metrics: ToolPerformanceItem[]
  approval_status_counts: Record<string, number>
  avg_approval_wait_ms: number | null
  research_status_counts: Record<string, number>
  synthetic_domain_runs: Record<string, SyntheticEvalSummaryBlock>
}

export type LLMUsageEventStatus =
  | 'succeeded'
  | 'provider_error'
  | 'timeout'
  | 'rate_limited'
  | 'cancelled'
  | 'abandoned'

export interface LLMUsageEventRead {
  id: string
  invocation_id: string
  agent_run_id: string | null
  evaluation_run_id: string | null
  request_id: string | null
  trace_id: string | null
  span_id: string | null
  parent_span_id: string | null
  call_kind: string
  operation_name: string
  primary_provider: string
  provider: string
  model: string
  attempt_number: number
  repair_attempt: number
  is_retry: boolean
  is_fallback: boolean
  status: LLMUsageEventStatus | string
  error_category: string | null
  abandoned_executor_thread: boolean
  counts_toward_totals: boolean
  input_tokens: number | null
  output_tokens: number | null
  total_tokens: number | null
  usage_source: string
  estimated_cost_usd: number | null
  cost_status: string
  latency_ms: number
  started_at: string | null
  ended_at: string | null
  created_at: string
}

export interface LLMUsageEventListResponse {
  items: LLMUsageEventRead[]
  total: number
  limit: number
  offset: number
  window_start: string
  window_end: string
  data_origin: 'live_production_telemetry' | string
}

export interface TelemetryEventFilters extends AnalyticsDateWindowParams {
  trace_id?: string
  request_id?: string
  agent_run_id?: string
  invocation_id?: string
  provider?: string
  model?: string
  status?: LLMUsageEventStatus | ''
  limit?: number
  offset?: number
}
