import { AxiosError, AxiosHeaders } from 'axios'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { agentService } from '../services/agents/agentService'
import { authService } from '../services/auth/authService'
import { setAccessToken } from '../services/auth/tokenStore'
import { analyticsService } from '../services/evaluations/analyticsService'
import { evaluationService } from '../services/evaluations/evaluationService'
import { securityService } from '../services/security/securityService'
import type { User } from '../types/auth'
import type {
  AgentPerformanceAnalyticsResponse,
  EvaluationComparisonResponse,
  EvaluationDatasetListResponse,
  EvaluationResultListResponse,
  EvaluationRunListResponse,
  EvaluationRunRead,
  LLMUsageAnalyticsResponse,
  OverviewAnalyticsResponse,
  RAGQualityAnalyticsResponse,
} from '../types/evaluation'

vi.mock('../services/auth/authService', () => ({
  authService: {
    register: vi.fn(),
    login: vi.fn(),
    restoreSession: vi.fn(),
    logout: vi.fn(),
    getMe: vi.fn(),
    listUsers: vi.fn(),
    getHealth: vi.fn(),
  },
}))

vi.mock('../services/security/securityService', () => ({
  securityService: {
    getReadiness: vi.fn(),
    getSecuritySummary: vi.fn(),
    listSecurityEvents: vi.fn(),
  },
}))

vi.mock('../services/agents/agentService', () => ({
  agentService: {
    getCapabilities: vi.fn(),
    runAgent: vi.fn(),
    listRuns: vi.fn(),
    getRun: vi.fn(),
  },
}))

vi.mock('../services/evaluations/analyticsService', () => ({
  analyticsService: {
    getOverview: vi.fn(),
    getLlmUsage: vi.fn(),
    getRagQuality: vi.fn(),
    getAgentPerformance: vi.fn(),
    listTelemetryEvents: vi.fn(),
  },
}))

vi.mock('../services/evaluations/evaluationService', () => ({
  evaluationService: {
    listDatasets: vi.fn(),
    listRuns: vi.fn(),
    startRun: vi.fn(),
    getRun: vi.fn(),
    listRunResults: vi.fn(),
    cancelRun: vi.fn(),
    compareRuns: vi.fn(),
  },
}))

const mockedAuth = vi.mocked(authService)
const mockedSec = vi.mocked(securityService)
const mockedAgent = vi.mocked(agentService)
const mockedAnalytics = vi.mocked(analyticsService)
const mockedEval = vi.mocked(evaluationService)

const EMPLOYEE_USER: User = {
  id: 'emp-1',
  email: 'emp@company.com',
  full_name: 'Employee User',
  role: 'employee',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const ADMIN_USER: User = {
  id: 'admin-1',
  email: 'admin@example.com',
  full_name: 'Platform Admin',
  role: 'admin',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const DATASETS_FIXTURE: EvaluationDatasetListResponse = {
  items: [
    {
      id: 'ds-1',
      name: 'copilot_knowledge_eval',
      version: '1.0.0',
      category: 'knowledge',
      description: 'Offline RAG retrieval and groundedness cases.',
      checksum_sha256: '6b1a845b5117adc6d5f014fae46ad9b372030e217efa43228dc65f069bb223e4',
      case_count: 10,
      is_synthetic: true,
      created_at: '2026-12-23T16:10:00Z',
    },
    {
      id: 'ds-2',
      name: 'copilot_operations_and_hitl_eval',
      version: '1.0.0',
      category: 'operations',
      description: 'Operations tool selection and approval safety cases.',
      checksum_sha256: 'c3ca605e4c109f84ede6b8d9a672c6eacb2802dcfd1e7087e1e2a68e834c183c',
      case_count: 18,
      is_synthetic: true,
      created_at: '2026-12-23T16:10:00Z',
    },
  ],
  total: 2,
  data_origin: 'synthetic_fixture',
}

const COMPLETED_RUN: EvaluationRunRead = {
  id: 'run-1',
  run_identifier: 'eval-run-001',
  dataset_id: 'ds-1',
  dataset_name: 'copilot_knowledge_eval',
  dataset_version: '1.0.0',
  triggered_by_user_id: 'admin-1',
  idempotency_key: 'idem-1',
  status: 'completed',
  eval_mode: 'offline_deterministic',
  data_origin: 'synthetic_fixture',
  code_revision: 'abc1234',
  model_configuration: { offline_only: true },
  k_values: [3, 5, 10],
  summary_metrics: [
    {
      metric_name: 'recall_at_5',
      tier: 'deterministic',
      evaluated_count: 7,
      not_applicable_count: 3,
      unknown_count: 0,
      skipped_count: 0,
      mean_value: 0.857,
      min_value: 0.0,
      max_value: 1.0,
      pass_rate: 1.0,
      threshold: 0.7,
      threshold_passed: true,
    },
    {
      metric_name: 'ragas_faithfulness',
      tier: 'llm_judge',
      evaluated_count: 0,
      not_applicable_count: 0,
      unknown_count: 0,
      skipped_count: 10,
      mean_value: null,
      min_value: null,
      max_value: null,
      pass_rate: null,
      threshold: null,
      threshold_passed: null,
    },
  ],
  total_cases: 10,
  passed_cases: 10,
  failed_cases: 0,
  case_pass_rate: 1.0,
  total_tokens: null,
  estimated_cost_usd: null,
  threshold_failures: [],
  error_summary: null,
  baseline_run_id: null,
  trace_id: 'trace-eval-001',
  langfuse_exported: false,
  started_at: '2026-12-23T16:45:00Z',
  completed_at: '2026-12-23T16:45:02Z',
  created_at: '2026-12-23T16:45:00Z',
}

const BASELINE_RUN: EvaluationRunRead = {
  ...COMPLETED_RUN,
  id: 'run-0',
  run_identifier: 'eval-run-000',
  status: 'threshold_failed',
  passed_cases: 9,
  failed_cases: 1,
  case_pass_rate: 0.9,
  threshold_failures: ['recall_at_5 below threshold'],
  trace_id: 'trace-eval-000',
}

const OVERVIEW_FIXTURE: OverviewAnalyticsResponse = {
  window_start: '2026-11-24T00:00:00Z',
  window_end: '2026-12-23T23:59:59Z',
  live_data_origin: 'live_production_telemetry',
  eval_data_origin: 'synthetic_fixture',
  total_runs: 10,
  succeeded_runs: 8,
  failed_runs: 1,
  timed_out_runs: 1,
  rejected_runs: 0,
  awaiting_approval_runs: 0,
  running_runs: 0,
  success_rate_denominator: 10,
  workflow_success_rate: 0.8,
  avg_latency_ms: 1250,
  p95_latency_ms: 3400,
  total_counted_llm_attempts: 0,
  physical_llm_attempts: 0,
  secondary_abandoned_notifications: 0,
  known_input_tokens: null,
  known_output_tokens: null,
  known_total_tokens: null,
  unknown_token_event_count: 0,
  known_cost_usd: null,
  known_cost_event_count: 0,
  unknown_cost_event_count: 0,
  known_cost_coverage_rate: null,
  total_eval_runs: 2,
  completed_eval_runs: 2,
  failed_eval_runs: 0,
  latest_eval_pass_rate: 1.0,
  error_categories: [{ error_category: 'provider_timeout', count: 1 }],
}

const EMPTY_LLM_USAGE_FIXTURE: LLMUsageAnalyticsResponse = {
  window_start: '2026-11-24T00:00:00Z',
  window_end: '2026-12-23T23:59:59Z',
  data_origin: 'live_production_telemetry',
  physical_attempts: 0,
  total_attempts: 0,
  counted_attempts: 0,
  succeeded_count: 0,
  failed_count: 0,
  retry_count: 0,
  fallback_count: 0,
  timeout_count: 0,
  rate_limited_count: 0,
  cancelled_count: 0,
  secondary_abandoned_notifications: 0,
  abandoned_count: 0,
  provider_error_count: 0,
  known_total_tokens: null,
  known_usage_attempts: 0,
  unknown_token_attempts: 0,
  known_usage_coverage_rate: null,
  known_cost_usd: null,
  known_cost_attempts: 0,
  known_cost_coverage_rate: null,
  unknown_cost_attempts: 0,
  by_provider_model: [],
}

const POPULATED_LLM_USAGE_FIXTURE: LLMUsageAnalyticsResponse = {
  ...EMPTY_LLM_USAGE_FIXTURE,
  physical_attempts: 3,
  total_attempts: 3,
  counted_attempts: 2,
  succeeded_count: 2,
  failed_count: 1,
  retry_count: 1,
  fallback_count: 1,
  timeout_count: 1,
  secondary_abandoned_notifications: 1,
  abandoned_count: 1,
  known_total_tokens: 450,
  known_usage_attempts: 2,
  unknown_token_attempts: 1,
  known_usage_coverage_rate: 0.666667,
  known_cost_usd: null,
  known_cost_attempts: 0,
  known_cost_coverage_rate: 0,
  unknown_cost_attempts: 3,
  by_provider_model: [
    {
      provider: 'gemini',
      model: 'gemini-2.5-flash',
      physical_attempts: 2,
      total_attempts: 2,
      counted_attempts: 1,
      succeeded_attempts: 1,
      failed_attempts: 1,
      retry_attempts: 1,
      fallback_attempts: 0,
      timeout_attempts: 1,
      rate_limited_attempts: 0,
      cancelled_attempts: 0,
      secondary_abandoned_notifications: 1,
      abandoned_attempts: 1,
      provider_error_attempts: 0,
      avg_latency_ms: 920,
      p95_latency_ms: 1400,
      known_input_tokens: 150,
      known_output_tokens: 50,
      known_total_tokens: 200,
      known_usage_attempts: 1,
      unknown_token_attempts: 1,
      known_cost_usd: null,
      known_cost_attempts: 0,
      unknown_cost_attempts: 2,
      known_cost_coverage_rate: 0,
    },
  ],
}

const RAG_QUALITY_FIXTURE: RAGQualityAnalyticsResponse = {
  window_start: '2026-11-24T00:00:00Z',
  window_end: '2026-12-23T23:59:59Z',
  synthetic_evaluation: {
    data_origin: 'synthetic_fixture',
    run_id: 'run-1',
    dataset_name: 'copilot_knowledge_eval',
    dataset_version: '1.0.0',
    status: 'completed',
    case_pass_rate: 1.0,
    completed_at: '2026-12-23T16:45:02Z',
    metrics: COMPLETED_RUN.summary_metrics,
  },
  live_runtime_retrieval: {
    data_origin: 'live_production_telemetry',
    total_knowledge_runs: 3,
    avg_retrieval_duration_ms: 420,
    avg_retrieved_candidates: 5.0,
    avg_selected_evidence: 3.0,
    avg_citations: 2.0,
    answer_status_counts: { answered: 3 },
  },
}

const AGENT_PERF_FIXTURE: AgentPerformanceAnalyticsResponse = {
  window_start: '2026-11-24T00:00:00Z',
  window_end: '2026-12-23T23:59:59Z',
  data_origin: 'live_production_telemetry',
  by_intent: [
    {
      detected_intent: 'knowledge_query',
      total_runs: 3,
      succeeded_runs: 3,
      failed_runs: 0,
      timed_out_runs: 0,
      success_rate: 1.0,
      avg_duration_ms: 880,
    },
  ],
  tool_metrics: [
    {
      tool_name: 'lookup_order',
      total_calls: 4,
      succeeded_calls: 4,
      failed_calls: 0,
      success_rate: 1.0,
      avg_duration_ms: 42,
      error_categories: [],
    },
  ],
  approval_status_counts: { executed: 1 },
  avg_approval_wait_ms: 5200,
  research_status_counts: {},
  synthetic_domain_runs: {
    operations: {
      data_origin: 'synthetic_fixture',
      run_id: null,
      dataset_name: null,
      dataset_version: null,
      status: null,
      case_pass_rate: null,
      completed_at: null,
      metrics: [],
    },
  },
}

const RESULTS_FIXTURE: EvaluationResultListResponse = {
  items: [
    {
      id: 'res-1',
      evaluation_run_id: 'run-1',
      evaluation_case_id: 'case-1',
      case_identifier: 'know-direct-factual-001',
      category: 'knowledge',
      subcategory: 'direct_factual',
      metric_name: 'recall_at_5',
      metric_tier: 'deterministic',
      metric_status: 'evaluated',
      metric_value: 1.0,
      pass_fail: true,
      threshold: 0.7,
      duration_ms: 1,
      details_json: { matched_ids: ['doc-1'] },
      created_at: '2026-12-23T16:45:01Z',
    },
    {
      id: 'res-2',
      evaluation_run_id: 'run-1',
      evaluation_case_id: 'case-2',
      case_identifier: 'know-no-evidence-005',
      category: 'knowledge',
      subcategory: 'negative',
      metric_name: 'ragas_faithfulness',
      metric_tier: 'llm_judge',
      metric_status: 'skipped',
      metric_value: null,
      pass_fail: null,
      threshold: null,
      duration_ms: 0,
      details_json: {},
      created_at: '2026-12-23T16:45:01Z',
    },
  ],
  total: 2,
  limit: 25,
  offset: 0,
  evaluation_run_id: 'run-1',
  data_origin: 'synthetic_fixture',
}

const COMPARISON_FIXTURE: EvaluationComparisonResponse = {
  current_run_id: 'run-1',
  baseline_run_id: 'run-0',
  dataset_name: 'copilot_knowledge_eval',
  current_dataset_version: '1.0.0',
  baseline_dataset_version: '1.0.0',
  current_case_pass_rate: 1.0,
  baseline_case_pass_rate: 0.9,
  pass_rate_delta: 0.1,
  metric_deltas: [
    {
      metric_name: 'recall_at_5',
      baseline_mean: 0.714,
      current_mean: 0.857,
      delta: 0.143,
      status: 'improved',
    },
    {
      metric_name: 'ragas_faithfulness',
      baseline_mean: null,
      current_mean: null,
      delta: null,
      status: 'unknown',
    },
  ],
  regressions: [],
  data_origin: 'synthetic_fixture',
}

function makeAxiosError(status: number, detail: string): AxiosError {
  const err = new AxiosError(detail)
  err.response = {
    status,
    statusText: 'Error',
    headers: new AxiosHeaders(),
    config: { headers: new AxiosHeaders() },
    data: { detail },
  }
  return err
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  )
}

async function renderAdminEvaluations() {
  mockedAuth.restoreSession.mockResolvedValueOnce({
    access_token: 'admin-token',
    token_type: 'bearer',
    expires_in: 900,
    user: ADMIN_USER,
  })
  renderAt('/evaluations')
  await screen.findByRole(
    'heading',
    { name: /ai evaluation & observability/i },
    { timeout: 6000 },
  )
}

describe('Phase 9 Stage 4 — Evaluation & Analytics Dashboard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setAccessToken('test-jwt')
    mockedAuth.getHealth.mockResolvedValue({
      status: 'healthy',
      environment: 'development',
      dependencies: { database: 'ok', redis: 'ok' },
    })
    mockedSec.getReadiness.mockResolvedValue({
      status: 'ready',
      litellm_loaded: true,
      primary_configured: true,
      fallback_configured: true,
      research_configured: true,
      last_error_category: null,
      updated_at: '2026-12-23T16:40:00Z',
    })
    mockedSec.getSecuritySummary.mockResolvedValue({
      total_events_24h: 0,
      blocked_requests_24h: 0,
      rate_limit_events_24h: 0,
      ai_runtime_status: 'ready',
      category_counts: {},
      recent_events: [],
    })
    mockedSec.listSecurityEvents.mockResolvedValue({ items: [], total: 0 })
    mockedAuth.listUsers.mockResolvedValue({ items: [ADMIN_USER, EMPLOYEE_USER], total: 2 })
    mockedAgent.listRuns.mockResolvedValue({ items: [], total: 0 })
    mockedAnalytics.getOverview.mockResolvedValue(OVERVIEW_FIXTURE)
    mockedAnalytics.getLlmUsage.mockResolvedValue(EMPTY_LLM_USAGE_FIXTURE)
    mockedAnalytics.getRagQuality.mockResolvedValue(RAG_QUALITY_FIXTURE)
    mockedAnalytics.getAgentPerformance.mockResolvedValue(AGENT_PERF_FIXTURE)
    mockedAnalytics.listTelemetryEvents.mockResolvedValue({
      items: [],
      total: 0,
      limit: 25,
      offset: 0,
      window_start: '2026-11-24T00:00:00Z',
      window_end: '2026-12-23T23:59:59Z',
      data_origin: 'live_production_telemetry',
    })
    mockedEval.listDatasets.mockResolvedValue(DATASETS_FIXTURE)
    mockedEval.listRuns.mockResolvedValue({
      items: [COMPLETED_RUN, BASELINE_RUN],
      total: 2,
      limit: 10,
      offset: 0,
    })
    mockedEval.listRunResults.mockResolvedValue(RESULTS_FIXTURE)
    mockedEval.compareRuns.mockResolvedValue(COMPARISON_FIXTURE)
  })

  it('hides Evaluation nav item and denies direct /evaluations access to employees without fetching analytics', async () => {
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'emp-token',
      token_type: 'bearer',
      expires_in: 900,
      user: EMPLOYEE_USER,
    })

    renderAt('/evaluations')

    expect(await screen.findByText(/administrator access required/i)).toBeInTheDocument()
    expect(screen.getByText(/http 403/i)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /evaluation/i })).not.toBeInTheDocument()
    expect(mockedAnalytics.getOverview).not.toHaveBeenCalled()
    expect(mockedEval.listDatasets).not.toHaveBeenCalled()
  })

  it('redirects unauthenticated users accessing /evaluations to /login', async () => {
    setAccessToken(null)
    mockedAuth.restoreSession.mockResolvedValueOnce(null)

    renderAt('/evaluations')

    expect(await screen.findByRole('heading', { name: /sign in to ops copilot/i })).toBeInTheDocument()
    expect(mockedAnalytics.getOverview).not.toHaveBeenCalled()
  })

  it('renders admin navigation link and Overview tab with null token/cost kept Unknown and lazy tab fetching', async () => {
    const user = userEvent.setup()
    await renderAdminEvaluations()

    const evalLinks = screen.getAllByRole('link', { name: /evaluation/i })
    expect(evalLinks.some((el) => el.getAttribute('href') === '/evaluations')).toBe(true)

    expect(await screen.findByText('80.0%')).toBeInTheDocument()
    expect(screen.getByText(/Denominator: 8 \/ 10 terminal runs/i)).toBeInTheDocument()
    // Null token/cost must show Unknown rather than 0
    expect(screen.getAllByText('Unknown').length).toBeGreaterThanOrEqual(2)
    expect(screen.queryByText('$0.0000')).not.toBeInTheDocument()

    // Active-tab fetching only: analyticsService.getLlmUsage not yet called
    expect(mockedAnalytics.getOverview).toHaveBeenCalledTimes(1)
    expect(mockedAnalytics.getLlmUsage).not.toHaveBeenCalled()

    // Switch to LLM Usage tab: empty telemetry state
    await user.click(screen.getByRole('tab', { name: /llm usage/i }))
    expect(
      await screen.findByText(/No LLM usage has been recorded since durable telemetry was enabled/i),
    ).toBeInTheDocument()
  })

  it('displays error banner with retry and populated LLM usage null-cost handling', async () => {
    const user = userEvent.setup()
    mockedAnalytics.getOverview.mockRejectedValueOnce(new Error('Backend unavailable'))
    await renderAdminEvaluations()

    expect(await screen.findByRole('alert')).toHaveTextContent(/backend unavailable/i)
    mockedAnalytics.getOverview.mockResolvedValueOnce(OVERVIEW_FIXTURE)
    await user.click(screen.getByRole('button', { name: /retry/i }))
    expect(await screen.findByText('80.0%')).toBeInTheDocument()

    mockedAnalytics.getLlmUsage.mockResolvedValueOnce(POPULATED_LLM_USAGE_FIXTURE)
    await user.click(screen.getByRole('tab', { name: /llm usage/i }))
    expect(await screen.findByText('gemini-2.5-flash')).toBeInTheDocument()
    expect(screen.getAllByText('Unknown').length).toBeGreaterThanOrEqual(1)
  })

  it('validates custom date range (>90 days) and executes date preset refetches', async () => {
    const user = userEvent.setup()
    await renderAdminEvaluations()
    await screen.findByText('80.0%')

    await user.click(screen.getByRole('button', { name: /last 7 days/i }))
    await waitFor(() => expect(mockedAnalytics.getOverview).toHaveBeenCalledTimes(2))

    await user.click(screen.getByRole('button', { name: /custom range/i }))
    const startInput = screen.getByLabelText(/start date/i)
    const endInput = screen.getByLabelText(/end date/i)
    fireEvent.change(startInput, { target: { value: '2026-01-01' } })
    fireEvent.change(endInput, { target: { value: '2026-12-01' } })
    await user.click(screen.getByRole('button', { name: /apply range/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(/cannot exceed 90 days/i)
    expect(mockedAnalytics.getOverview).toHaveBeenCalledTimes(2)
  })

  it('renders RAG Quality (skipped Ragas, synthetic warning) and Agent Performance tabs', async () => {
    const user = userEvent.setup()
    await renderAdminEvaluations()
    await screen.findByText('80.0%')

    await user.click(screen.getByRole('tab', { name: /rag quality/i }))
    expect(await screen.findByText(/must not be interpreted as live production accuracy/i)).toBeInTheDocument()
    expect(screen.getAllByText('ragas_faithfulness').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('Skipped').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText(/— \(not evaluated\)/i).length).toBeGreaterThanOrEqual(1)

    await user.click(screen.getByRole('tab', { name: /agent performance/i }))
    expect((await screen.findAllByText('knowledge_query')).length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('lookup_order')).toBeInTheDocument()
    expect(screen.getAllByText('Not Run Yet').length).toBeGreaterThanOrEqual(1)
  })

  it('submits offline evaluation once, polls until terminal completion, inspects results and comparison, and paginates history', async () => {
    const user = userEvent.setup()
    const pendingRun: EvaluationRunRead = {
      ...COMPLETED_RUN,
      id: 'run-new',
      run_identifier: 'eval-run-new',
      status: 'pending',
      passed_cases: 0,
      case_pass_rate: null,
      completed_at: null,
    }
    const finishedRun: EvaluationRunRead = {
      ...pendingRun,
      status: 'completed',
      passed_cases: 10,
      case_pass_rate: 1.0,
      completed_at: '2026-12-23T16:46:00Z',
    }
    const pagedList: EvaluationRunListResponse = {
      items: [COMPLETED_RUN, BASELINE_RUN],
      total: 15,
      limit: 10,
      offset: 0,
    }
    mockedEval.listRuns.mockResolvedValue(pagedList)
    mockedEval.startRun.mockResolvedValueOnce(pendingRun)
    mockedEval.getRun.mockResolvedValueOnce(finishedRun)

    await renderAdminEvaluations()
    await screen.findByText('80.0%')

    await user.click(screen.getByRole('tab', { name: /evaluation runs/i }))
    await waitFor(() =>
      expect(screen.getAllByText('copilot_operations_and_hitl_eval').length).toBeGreaterThanOrEqual(1),
    )

    // Select dataset & submit
    const submitBtn = screen.getByRole('button', { name: /run offline evaluation/i })
    await waitFor(() => expect(submitBtn).not.toBeDisabled())
    await user.click(submitBtn)
    await waitFor(() => expect(mockedEval.startRun).toHaveBeenCalledTimes(1))
    const submitPayload = mockedEval.startRun.mock.calls[0][0]
    expect(submitPayload.dataset_name).toBe('copilot_knowledge_eval')
    expect(submitPayload.idempotency_key).toMatch(/^ui-eval-/)

    // Wait for bounded poll to resolve run-new -> completed
    await waitFor(() => expect(mockedEval.getRun).toHaveBeenCalledWith('run-new', expect.any(AbortSignal)), {
      timeout: 3500,
    })
    expect(await screen.findByText(/Evaluation Run Details — eval-run-new/i)).toBeInTheDocument()
    // Skipped case metric has pass_fail=null -> shows N/A, never Pass
    expect(screen.getAllByText('N/A').length).toBeGreaterThanOrEqual(1)

    // Compare compatible runs
    const compareButtons = screen.getAllByRole('button', { name: /^compare$/i })
    await user.click(compareButtons[0])
    expect(await screen.findByText(/Baseline Comparison/i)).toBeInTheDocument()
    await waitFor(() => expect(mockedEval.compareRuns).toHaveBeenCalledWith('run-1', 'run-0', expect.any(AbortSignal)))
    expect(screen.getByText('Improved')).toBeInTheDocument()
    expect(screen.getByText('Unavailable')).toBeInTheDocument()

    // Test pagination click on history (Next -> offset=10)
    const nextButtons = screen.getAllByRole('button', { name: /^next$/i })
    await user.click(nextButtons[0])
    await waitFor(() =>
      expect(mockedEval.listRuns).toHaveBeenCalledWith(
        expect.objectContaining({ offset: 10, limit: 10 }),
        expect.any(AbortSignal),
      ),
    )

    // Tracing tab renders disabled Langfuse state without fake timeline
    await user.click(screen.getByRole('tab', { name: /tracing/i }))
    expect(await screen.findByText(/Langfuse: Disabled \(Local Structured Tracing\)/i)).toBeInTheDocument()
    expect(screen.getByText('trace-eval-001')).toBeInTheDocument()
  })

  it('renders populated per-attempt telemetry events with filters and abandoned notification distinction in Tracing tab', async () => {
    const user = userEvent.setup()
    mockedAnalytics.listTelemetryEvents.mockResolvedValue({
      items: [
        {
          id: 'evt-1',
          invocation_id: 'inv-001',
          agent_run_id: 'run-uuid-1',
          evaluation_run_id: null,
          request_id: 'req-uuid-1',
          trace_id: 'trace-live-1',
          span_id: 'span-1',
          parent_span_id: 'parent-1',
          call_kind: 'chat',
          operation_name: 'litellm.ainvoke_chat',
          primary_provider: 'gemini',
          provider: 'groq',
          model: 'groq/openai/gpt-oss-20b',
          attempt_number: 2,
          repair_attempt: 0,
          is_retry: false,
          is_fallback: true,
          status: 'succeeded',
          error_category: null,
          abandoned_executor_thread: false,
          counts_toward_totals: true,
          input_tokens: 120,
          output_tokens: 45,
          total_tokens: 165,
          usage_source: 'provider_reported',
          estimated_cost_usd: 0.00012,
          cost_status: 'known',
          latency_ms: 820,
          started_at: '2026-12-23T17:25:00Z',
          ended_at: '2026-12-23T17:25:01Z',
          created_at: '2026-12-23T17:25:01Z',
        },
        {
          id: 'evt-2',
          invocation_id: 'inv-001',
          agent_run_id: 'run-uuid-1',
          evaluation_run_id: null,
          request_id: 'req-uuid-1',
          trace_id: 'trace-live-1',
          span_id: 'span-2',
          parent_span_id: 'parent-1',
          call_kind: 'chat',
          operation_name: 'litellm.ainvoke_chat',
          primary_provider: 'gemini',
          provider: 'gemini',
          model: 'gemini/gemini-3.5-flash-lite',
          attempt_number: 1,
          repair_attempt: 0,
          is_retry: false,
          is_fallback: false,
          status: 'abandoned',
          error_category: 'timeout',
          abandoned_executor_thread: true,
          counts_toward_totals: false,
          input_tokens: null,
          output_tokens: null,
          total_tokens: null,
          usage_source: 'unavailable',
          estimated_cost_usd: null,
          cost_status: 'unknown',
          latency_ms: 19400,
          started_at: '2026-12-23T17:24:40Z',
          ended_at: '2026-12-23T17:25:00Z',
          created_at: '2026-12-23T17:25:00Z',
        },
      ],
      total: 30,
      limit: 25,
      offset: 0,
      window_start: '2026-11-24T00:00:00Z',
      window_end: '2026-12-23T23:59:59Z',
      data_origin: 'live_production_telemetry',
    })

    await renderAdminEvaluations()
    await screen.findByText('80.0%')
    await user.click(screen.getByRole('tab', { name: /tracing/i }))

    expect(await screen.findByText('groq/openai/gpt-oss-20b')).toBeInTheDocument()
    expect(screen.getByText('Fallback')).toBeInTheDocument()
    expect(screen.getByText('Abandoned Notification')).toBeInTheDocument()
    expect(screen.getByText('Counted Physical')).toBeInTheDocument()
    expect(screen.getAllByText('Unknown').length).toBeGreaterThanOrEqual(2)

    // Filter by provider and apply
    await user.type(screen.getByLabelText(/filter telemetry by provider/i), 'groq')
    await user.click(screen.getByRole('button', { name: /apply filters/i }))
    await waitFor(() =>
      expect(mockedAnalytics.listTelemetryEvents).toHaveBeenCalledWith(
        expect.objectContaining({ provider: 'groq', offset: 0 }),
        expect.any(AbortSignal),
      ),
    )

    // Pagination Next -> offset=25
    await user.click(screen.getAllByRole('button', { name: /^next$/i })[0])
    await waitFor(() =>
      expect(mockedAnalytics.listTelemetryEvents).toHaveBeenCalledWith(
        expect.objectContaining({ offset: 25, limit: 25 }),
        expect.any(AbortSignal),
      ),
    )
  })

  it('handles cancel confirmation and HTTP 409 conflict safely by refreshing run state', async () => {
    const user = userEvent.setup()

    const runningRow: EvaluationRunRead = {
      ...COMPLETED_RUN,
      id: 'run-active',
      run_identifier: 'eval-run-active',
      status: 'running',
      completed_at: null,
    }
    mockedEval.listRuns.mockResolvedValue({
      items: [runningRow],
      total: 1,
      limit: 10,
      offset: 0,
    })
    mockedEval.cancelRun.mockRejectedValueOnce(makeAxiosError(409, 'Already completed'))
    mockedEval.getRun.mockResolvedValue({ ...runningRow, status: 'completed' })

    await renderAdminEvaluations()
    await screen.findByText('80.0%')
    await user.click(screen.getByRole('tab', { name: /evaluation runs/i }))

    const cancelBtn = await screen.findByRole('button', { name: /^cancel$/i })
    await user.click(cancelBtn)

    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /confirm cancellation/i }))

    await waitFor(() => expect(mockedEval.cancelRun).toHaveBeenCalledWith('run-active'))
    await waitFor(() => expect(mockedEval.getRun).toHaveBeenCalledWith('run-active'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('prevents double submission while evaluation request is in flight', async () => {
    const user = userEvent.setup()

    let resolveStart!: (val: EvaluationRunRead) => void
    mockedEval.startRun.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStart = resolve
        }),
    )

    await renderAdminEvaluations()
    await screen.findByText('80.0%')
    await user.click(screen.getByRole('tab', { name: /evaluation runs/i }))

    await waitFor(() =>
      expect(screen.getAllByText('copilot_knowledge_eval').length).toBeGreaterThanOrEqual(1),
    )
    const submitBtn = screen.getByRole('button', { name: /run offline evaluation/i })
    await waitFor(() => expect(submitBtn).not.toBeDisabled())
    await user.click(submitBtn)
    await waitFor(() => expect(submitBtn).toBeDisabled())
    await user.click(submitBtn)
    expect(mockedEval.startRun).toHaveBeenCalledTimes(1)

    await act(async () => {
      resolveStart(COMPLETED_RUN)
    })
  })
})
