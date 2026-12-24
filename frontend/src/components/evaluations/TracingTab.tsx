import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Activity, Info, RefreshCw } from 'lucide-react'
import { agentService } from '../../services/agents/agentService'
import { analyticsService } from '../../services/evaluations/analyticsService'
import { evaluationService } from '../../services/evaluations/evaluationService'
import { securityService } from '../../services/security/securityService'
import type { AgentRunRead } from '../../types/agent'
import type { ReadinessResponse } from '../../types/auth'
import type {
  AnalyticsDateWindowParams,
  EvaluationRunRead,
  LLMUsageAnalyticsResponse,
  LLMUsageEventRead,
  LLMUsageEventStatus,
} from '../../types/evaluation'
import type { SecurityEventRead } from '../../types/security'
import { extractApiErrorMessage } from '../../utils/errors'
import {
  formatEstimatedCostUsd,
  formatLatencyMs,
  formatLocalDateTime,
  formatNumber,
} from '../../utils/evaluationFormat'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import {
  CopyIdButton,
  EmptyStateBox,
  ErrorBanner,
  EvalRunStatusBadge,
  LoadingSkeletonGrid,
} from './EvaluationShared'

const EVENTS_PAGE_SIZE = 25

function eventStatusBadge(status: string) {
  switch (status) {
    case 'succeeded':
      return <Badge variant="emerald">succeeded</Badge>
    case 'timeout':
    case 'rate_limited':
      return <Badge variant="amber">{status}</Badge>
    case 'provider_error':
      return <Badge variant="rose">{status}</Badge>
    case 'abandoned':
      return <Badge variant="slate">abandoned (secondary)</Badge>
    case 'cancelled':
      return <Badge variant="slate">cancelled</Badge>
    default:
      return <Badge variant="slate">{status}</Badge>
  }
}

export function TracingTab({
  windowParams,
}: {
  windowParams: AnalyticsDateWindowParams
}) {
  const [evalRuns, setEvalRuns] = useState<EvaluationRunRead[]>([])
  const [telemetryEvents, setTelemetryEvents] = useState<LLMUsageEventRead[]>([])
  const [eventsTotal, setEventsTotal] = useState(0)
  const [eventsOffset, setEventsOffset] = useState(0)
  const [expandedEventId, setExpandedEventId] = useState<string | null>(null)

  const [traceFilter, setTraceFilter] = useState('')
  const [requestFilter, setRequestFilter] = useState('')
  const [agentRunFilter, setAgentRunFilter] = useState('')
  const [invocationFilter, setInvocationFilter] = useState('')
  const [providerFilter, setProviderFilter] = useState('')
  const [modelFilter, setModelFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState<LLMUsageEventStatus | ''>('')
  const [appliedFilters, setAppliedFilters] = useState({
    trace_id: '',
    request_id: '',
    agent_run_id: '',
    invocation_id: '',
    provider: '',
    model: '',
    status: '' as LLMUsageEventStatus | '',
  })

  const [adminAgentRuns, setAdminAgentRuns] = useState<AgentRunRead[]>([])
  const [securityEvents, setSecurityEvents] = useState<SecurityEventRead[]>([])
  const [llmUsage, setLlmUsage] = useState<LLMUsageAnalyticsResponse | null>(null)
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const loadTraceData = useCallback(
    async (signal?: AbortSignal) => {
      setIsLoading(true)
      setError(null)
      try {
        const [eventsResp, runsResp, agentRunsResp, secEventsResp, usageResp, readinessResp] =
          await Promise.all([
            analyticsService.listTelemetryEvents(
              {
                ...windowParams,
                trace_id: appliedFilters.trace_id || undefined,
                request_id: appliedFilters.request_id || undefined,
                agent_run_id: appliedFilters.agent_run_id || undefined,
                invocation_id: appliedFilters.invocation_id || undefined,
                provider: appliedFilters.provider || undefined,
                model: appliedFilters.model || undefined,
                status: appliedFilters.status,
                limit: EVENTS_PAGE_SIZE,
                offset: eventsOffset,
              },
              signal,
            ),
            evaluationService.listRuns({ limit: 15, offset: 0 }, signal),
            agentService.listRuns(15).catch(() => ({ items: [], total: 0 })),
            securityService.listSecurityEvents(15, 0).catch(() => ({ items: [], total: 0 })),
            analyticsService.getLlmUsage(windowParams, signal),
            securityService.getReadiness().catch(() => null),
          ])
        if (!signal?.aborted) {
          setTelemetryEvents(eventsResp.items)
          setEventsTotal(eventsResp.total)
          setEvalRuns(runsResp.items)
          setAdminAgentRuns(agentRunsResp.items)
          setSecurityEvents(secEventsResp.items)
          setLlmUsage(usageResp)
          setReadiness(readinessResp)
        }
      } catch (err) {
        if (!signal?.aborted) {
          setError(extractApiErrorMessage(err, 'Failed to load telemetry correlation events.'))
        }
      } finally {
        if (!signal?.aborted) {
          setIsLoading(false)
        }
      }
    },
    [windowParams, appliedFilters, eventsOffset],
  )

  useEffect(() => {
    const controller = new AbortController()
    void loadTraceData(controller.signal)
    return () => controller.abort()
  }, [loadTraceData])

  const handleApplyFilters = (e: FormEvent) => {
    e.preventDefault()
    setEventsOffset(0)
    setAppliedFilters({
      trace_id: traceFilter.trim(),
      request_id: requestFilter.trim(),
      agent_run_id: agentRunFilter.trim(),
      invocation_id: invocationFilter.trim(),
      provider: providerFilter.trim(),
      model: modelFilter.trim(),
      status: statusFilter,
    })
  }

  const handleClearFilters = () => {
    setTraceFilter('')
    setRequestFilter('')
    setAgentRunFilter('')
    setInvocationFilter('')
    setProviderFilter('')
    setModelFilter('')
    setStatusFilter('')
    setEventsOffset(0)
    setAppliedFilters({
      trace_id: '',
      request_id: '',
      agent_run_id: '',
      invocation_id: '',
      provider: '',
      model: '',
      status: '',
    })
  }

  if (isLoading && telemetryEvents.length === 0 && evalRuns.length === 0 && !llmUsage) {
    return <LoadingSkeletonGrid count={4} />
  }

  const totalPages = Math.max(1, Math.ceil(eventsTotal / EVENTS_PAGE_SIZE))
  const currentPage = Math.floor(eventsOffset / EVENTS_PAGE_SIZE) + 1

  return (
    <div className="space-y-6">
      {/* Observability Configuration Status */}
      <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs leading-relaxed text-slate-700">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex items-start gap-2.5">
            <Info className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-slate-900">
                  Observability Integration Status
                </span>
                <Badge variant="slate">Langfuse: Disabled (Local Structured Tracing)</Badge>
                <Badge variant="emerald">PostgreSQL Telemetry Sink: Enabled</Badge>
                {readiness && (
                  <Badge variant={readiness.status === 'ready' ? 'emerald' : 'amber'}>
                    AI Runtime: {readiness.status}
                  </Badge>
                )}
              </div>
              <p>
                Langfuse external export is disabled (`LANGFUSE_ENABLED=false`), so no external
                trace URLs are generated. Per-attempt `llm_usage_events` metadata is persisted
                locally in PostgreSQL without raw prompts, LLM responses, customer records, or
                credentials. Workflow-node spans remain in structured JSON logs rather than a
                persistent PostgreSQL span table, so no full node timeline is fabricated here.
              </p>
            </div>
          </div>
          <Button
            type="button"
            variant="secondary"
            isLoading={isLoading}
            onClick={() => void loadTraceData()}
            className="shrink-0 py-1.5 text-xs"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
        </div>
      </div>

      {error && <ErrorBanner message={error} onRetry={() => void loadTraceData()} />}

      {/* Organization-Wide Per-Attempt LLM Telemetry Events */}
      <Card
        title={`Per-Attempt LLM Usage Telemetry (${eventsTotal})`}
        description="Sanitized attempt-level telemetry from GET /api/v1/evaluations/telemetry/events. Physical requests and secondary abandoned-thread notifications are labeled explicitly."
        action={<Badge variant="indigo">live_production_telemetry</Badge>}
      >
        <form onSubmit={handleApplyFilters} className="mb-4 space-y-3">
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            <input
              type="text"
              aria-label="Filter telemetry by trace ID"
              placeholder="Trace ID..."
              value={traceFilter}
              onChange={(e) => setTraceFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs"
            />
            <input
              type="text"
              aria-label="Filter telemetry by request ID"
              placeholder="Request ID..."
              value={requestFilter}
              onChange={(e) => setRequestFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs"
            />
            <input
              type="text"
              aria-label="Filter telemetry by agent run ID"
              placeholder="Agent Run UUID..."
              value={agentRunFilter}
              onChange={(e) => setAgentRunFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs"
            />
            <input
              type="text"
              aria-label="Filter telemetry by invocation ID"
              placeholder="Invocation ID..."
              value={invocationFilter}
              onChange={(e) => setInvocationFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs"
            />
            <input
              type="text"
              aria-label="Filter telemetry by provider"
              placeholder="Provider (gemini, groq)..."
              value={providerFilter}
              onChange={(e) => setProviderFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            />
            <input
              type="text"
              aria-label="Filter telemetry by model"
              placeholder="Model ID..."
              value={modelFilter}
              onChange={(e) => setModelFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs"
            />
            <select
              aria-label="Filter telemetry by status"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as LLMUsageEventStatus | '')}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            >
              <option value="">All statuses</option>
              <option value="succeeded">succeeded</option>
              <option value="provider_error">provider_error</option>
              <option value="timeout">timeout</option>
              <option value="rate_limited">rate_limited</option>
              <option value="cancelled">cancelled</option>
              <option value="abandoned">abandoned (secondary)</option>
            </select>
            <div className="flex gap-2">
              <Button type="submit" className="py-1.5 text-xs">
                Apply Filters
              </Button>
              <Button
                type="button"
                variant="secondary"
                onClick={handleClearFilters}
                className="py-1.5 text-xs"
              >
                Clear
              </Button>
            </div>
          </div>
        </form>

        {telemetryEvents.length === 0 ? (
          <EmptyStateBox
            title="No Per-Attempt LLM Telemetry Events Found"
            description="No llm_usage_events match the active window/filters. New completed, timed-out, or retried LLM invocations after Stage 3C activation will appear here."
          />
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Trace / Request / Run IDs</th>
                    <th className="py-2 pr-3">Provider / Model</th>
                    <th className="py-2 pr-3">Attempt</th>
                    <th className="py-2 pr-3">Status &amp; Type</th>
                    <th className="py-2 pr-3">Latency</th>
                    <th className="py-2 pr-3">Tokens (In / Out / Total)</th>
                    <th className="py-2 pr-3">Est. Cost</th>
                    <th className="py-2">Inspect</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {telemetryEvents.map((ev) => {
                    const isExpanded = expandedEventId === ev.id
                    const isAbandoned =
                      ev.status === 'abandoned' || ev.abandoned_executor_thread
                    return (
                      <tr key={ev.id} className="align-top">
                        <td className="py-2.5 pr-3">
                          <div>
                            <span className="text-[10px] uppercase text-slate-400">Trace: </span>
                            <CopyIdButton value={ev.trace_id} label="trace ID" />
                          </div>
                          <div>
                            <span className="text-[10px] uppercase text-slate-400">Req: </span>
                            <CopyIdButton value={ev.request_id} label="request ID" />
                          </div>
                          <div>
                            <span className="text-[10px] uppercase text-slate-400">Run: </span>
                            <CopyIdButton value={ev.agent_run_id} label="agent run ID" />
                          </div>
                        </td>
                        <td className="py-2.5 pr-3">
                          <div className="font-semibold text-slate-900">{ev.provider}</div>
                          <div className="font-mono text-[11px] text-slate-600">{ev.model}</div>
                          <div className="text-[11px] text-slate-400">
                            {ev.operation_name}
                          </div>
                        </td>
                        <td className="py-2.5 pr-3">
                          <div className="font-mono font-medium text-slate-800">
                            #{ev.attempt_number}
                            {ev.repair_attempt > 0 ? ` (repair ${ev.repair_attempt})` : ''}
                          </div>
                          <div className="mt-1 flex flex-wrap gap-1">
                            {ev.is_retry && <Badge variant="amber">Retry</Badge>}
                            {ev.is_fallback && <Badge variant="indigo">Fallback</Badge>}
                          </div>
                        </td>
                        <td className="py-2.5 pr-3">
                          <div className="flex flex-wrap gap-1">
                            {eventStatusBadge(ev.status)}
                            <Badge variant={isAbandoned ? 'slate' : 'indigo'}>
                              {ev.counts_toward_totals
                                ? 'Counted Physical'
                                : ev.status === 'abandoned'
                                  ? 'Abandoned Notification'
                                  : 'Non-Counted Attempt'}
                            </Badge>
                          </div>
                          {ev.error_category && (
                            <div className="mt-1 font-mono text-[11px] text-rose-600">
                              {ev.error_category}
                            </div>
                          )}
                        </td>
                        <td className="py-2.5 pr-3 text-slate-700">
                          {formatLatencyMs(ev.latency_ms)}
                        </td>
                        <td className="py-2.5 pr-3 text-slate-700">
                          <div>
                            {formatNumber(ev.input_tokens, '—')} /{' '}
                            {formatNumber(ev.output_tokens, '—')} /{' '}
                            <span className="font-semibold text-slate-900">
                              {formatNumber(ev.total_tokens, 'Unknown')}
                            </span>
                          </div>
                          <div className="text-[10px] text-slate-400">{ev.usage_source}</div>
                        </td>
                        <td className="py-2.5 pr-3">
                          <div className="font-medium text-slate-900">
                            {formatEstimatedCostUsd(ev.estimated_cost_usd)}
                          </div>
                          <div className="text-[10px] text-slate-400">{ev.cost_status}</div>
                        </td>
                        <td className="py-2.5">
                          <button
                            type="button"
                            onClick={() => setExpandedEventId(isExpanded ? null : ev.id)}
                            className="text-xs font-medium text-indigo-600 hover:underline"
                          >
                            {isExpanded ? 'Hide' : 'Details'}
                          </button>
                          {isExpanded && (
                            <div className="mt-2 space-y-1 rounded-lg border border-slate-200 bg-slate-50 p-2 text-[11px] text-slate-700">
                              <div>
                                Inv: <CopyIdButton value={ev.invocation_id} label="invocation ID" />
                              </div>
                              <div>
                                Span: <CopyIdButton value={ev.span_id} label="span ID" />
                              </div>
                              <div>
                                Parent:{' '}
                                <CopyIdButton value={ev.parent_span_id} label="parent span ID" />
                              </div>
                              <div>Start: {formatLocalDateTime(ev.started_at)}</div>
                              <div>End: {formatLocalDateTime(ev.ended_at)}</div>
                            </div>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>

            <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-600">
              <span>
                Page {currentPage} of {totalPages} ({eventsTotal} total events)
              </span>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  disabled={eventsOffset === 0}
                  onClick={() => setEventsOffset((o) => Math.max(0, o - EVENTS_PAGE_SIZE))}
                  className="py-1 text-xs"
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={eventsOffset + EVENTS_PAGE_SIZE >= eventsTotal}
                  onClick={() => setEventsOffset((o) => o + EVENTS_PAGE_SIZE)}
                  className="py-1 text-xs"
                >
                  Next
                </Button>
              </div>
            </div>
          </>
        )}
      </Card>

      {/* Evaluation Run Trace Correlation */}
      <Card
        title="Evaluation Run Trace Correlation"
        description="Correlation trace IDs and Langfuse export flags from GET /api/v1/evaluations/runs."
      >
        {evalRuns.length === 0 ? (
          <EmptyStateBox
            title="No Evaluation Traces Recorded"
            description="Run an offline evaluation in the Evaluation Runs tab to generate correlated trace IDs."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                <tr>
                  <th className="py-2 pr-3">Run Identifier</th>
                  <th className="py-2 pr-3">Trace ID</th>
                  <th className="py-2 pr-3">Dataset</th>
                  <th className="py-2 pr-3">Mode</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">Langfuse Export</th>
                  <th className="py-2">Started</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {evalRuns.map((run) => (
                  <tr key={run.id}>
                    <td className="py-2.5 pr-3 font-mono font-semibold text-slate-900">
                      {run.run_identifier}
                    </td>
                    <td className="py-2.5 pr-3">
                      <CopyIdButton value={run.trace_id} label="evaluation trace ID" />
                    </td>
                    <td className="py-2.5 pr-3 font-mono text-slate-700">
                      {run.dataset_name ?? run.dataset_id}
                    </td>
                    <td className="py-2.5 pr-3 text-slate-700">{run.eval_mode}</td>
                    <td className="py-2.5 pr-3">
                      <EvalRunStatusBadge status={run.status} />
                    </td>
                    <td className="py-2.5 pr-3">
                      <Badge variant={run.langfuse_exported ? 'emerald' : 'slate'}>
                        {run.langfuse_exported ? 'Exported' : 'Disabled / Local'}
                      </Badge>
                    </td>
                    <td className="py-2.5 text-slate-500">
                      {formatLocalDateTime(run.started_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {/* Provider Attempt Summary */}
      <Card
        title="Provider & Model Telemetry Summary (Window Aggregates)"
        description="Aggregate physical attempts, retries, fallbacks, latency, tokens, and estimated costs."
        action={
          <span className="inline-flex items-center gap-1.5 text-xs text-slate-500">
            <Activity className="h-3.5 w-3.5" />
            {llmUsage?.physical_attempts ?? 0} physical attempts
          </span>
        }
      >
        {!llmUsage || llmUsage.by_provider_model.length === 0 ? (
          <EmptyStateBox
            title="No Aggregated LLM Telemetry Yet"
            description="No llm_usage_events have been aggregated in the active UTC window."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                <tr>
                  <th className="py-2 pr-3">Provider</th>
                  <th className="py-2 pr-3">Model</th>
                  <th className="py-2 pr-3">Physical Attempts</th>
                  <th className="py-2 pr-3">Retry / Fallback</th>
                  <th className="py-2 pr-3">OK / Fail / Timeout</th>
                  <th className="py-2 pr-3">Avg Latency</th>
                  <th className="py-2 pr-3">Known Tokens</th>
                  <th className="py-2">Est. Cost</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {llmUsage.by_provider_model.map((row) => (
                  <tr key={`${row.provider}:${row.model}`}>
                    <td className="py-2.5 pr-3 font-medium text-slate-900">{row.provider}</td>
                    <td className="py-2.5 pr-3 font-mono text-slate-700">{row.model}</td>
                    <td className="py-2.5 pr-3">{row.physical_attempts}</td>
                    <td className="py-2.5 pr-3">
                      {row.retry_attempts} / {row.fallback_attempts}
                    </td>
                    <td className="py-2.5 pr-3">
                      {row.succeeded_attempts} / {row.failed_attempts} / {row.timeout_attempts}
                    </td>
                    <td className="py-2.5 pr-3">{formatLatencyMs(row.avg_latency_ms)}</td>
                    <td className="py-2.5 pr-3">{formatNumber(row.known_total_tokens, 'Unknown')}</td>
                    <td className="py-2.5">{formatEstimatedCostUsd(row.known_cost_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {/* Admin-Owned Agent Runs + Security Request Correlation */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Recent Agent Runs (Current Admin User)"
          description="Correlation IDs and provider metadata from GET /api/v1/agents/runs (scoped to current user)."
        >
          {adminAgentRuns.length === 0 ? (
            <EmptyStateBox
              title="No Agent Runs Owned by Current Admin"
              description="GET /api/v1/agents/runs is user-scoped. Organization-wide LLM attempts are shown in the telemetry table above."
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Agent Run ID</th>
                    <th className="py-2 pr-3">Request ID</th>
                    <th className="py-2 pr-3">Provider / Model</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2">Duration / Tokens</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {adminAgentRuns.map((ar) => (
                    <tr key={ar.id}>
                      <td className="py-2 pr-3">
                        <CopyIdButton value={ar.id} label="agent run ID" />
                      </td>
                      <td className="py-2 pr-3">
                        <CopyIdButton value={ar.request_id} label="request ID" />
                      </td>
                      <td className="py-2 pr-3">
                        <div className="text-slate-800">{ar.actual_provider ?? '—'}</div>
                        <div className="font-mono text-[11px] text-slate-500">
                          {ar.actual_model ?? ar.requested_model}
                          {ar.fallback_used ? ' (fallback)' : ''}
                        </div>
                      </td>
                      <td className="py-2 pr-3">
                        <Badge variant={ar.execution_status === 'succeeded' ? 'emerald' : 'amber'}>
                          {ar.execution_status}
                        </Badge>
                        {ar.safe_error_category && (
                          <div className="mt-1 font-mono text-[11px] text-rose-600">
                            {ar.safe_error_category}
                          </div>
                        )}
                      </td>
                      <td className="py-2 text-slate-700">
                        {formatLatencyMs(ar.duration_ms)} · {formatNumber(ar.total_tokens, 'Unknown')}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card
          title="Sanitized Security & Request Correlation"
          description="Correlation IDs from GET /api/v1/security/events (zero raw prompts or secrets)."
        >
          {securityEvents.length === 0 ? (
            <EmptyStateBox
              title="No Security Correlation Events"
              description="No recent guardrail, rate-limit, or security audit events recorded."
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Request ID</th>
                    <th className="py-2 pr-3">Agent Run ID</th>
                    <th className="py-2 pr-3">Category / Reason</th>
                    <th className="py-2">Outcome</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {securityEvents.map((ev) => (
                    <tr key={ev.event_id}>
                      <td className="py-2 pr-3">
                        <CopyIdButton value={ev.request_id} label="security request ID" />
                      </td>
                      <td className="py-2 pr-3">
                        <CopyIdButton value={ev.agent_run_id} label="security agent run ID" />
                      </td>
                      <td className="py-2 pr-3">
                        <div className="font-medium text-slate-800">{ev.event_category}</div>
                        <div className="font-mono text-[11px] text-slate-500">{ev.reason_code}</div>
                      </td>
                      <td className="py-2">
                        <Badge variant={ev.action_outcome === 'blocked' ? 'rose' : 'slate'}>
                          {ev.action_outcome}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}
