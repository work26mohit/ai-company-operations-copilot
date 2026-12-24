import { Badge } from '../ui/Badge'
import { Card } from '../ui/Card'
import type { OverviewAnalyticsResponse } from '../../types/evaluation'
import {
  formatEstimatedCostUsd,
  formatLatencyMs,
  formatNumber,
  formatPercent,
} from '../../utils/evaluationFormat'
import {
  EmptyStateBox,
  ErrorBanner,
  HorizontalBarList,
  LoadingSkeletonGrid,
  StatCard,
} from './EvaluationShared'

export function OverviewTab({
  data,
  isLoading,
  error,
  onRetry,
}: {
  data: OverviewAnalyticsResponse | null
  isLoading: boolean
  error: string | null
  onRetry: () => void
}) {
  if (isLoading && !data) {
    return <LoadingSkeletonGrid count={8} />
  }

  if (error) {
    return <ErrorBanner message={error} onRetry={onRetry} />
  }

  if (!data) {
    return (
      <EmptyStateBox
        title="Overview Analytics Unavailable"
        description="Select a valid reporting window and refresh to load organization-wide metrics."
      />
    )
  }

  const runOutcomeBars = [
    { label: 'Succeeded', value: data.succeeded_runs },
    { label: 'Failed', value: data.failed_runs },
    { label: 'Timed Out', value: data.timed_out_runs },
    { label: 'Rejected / Blocked', value: data.rejected_runs },
    { label: 'Awaiting Approval', value: data.awaiting_approval_runs },
    { label: 'Running', value: data.running_runs },
  ]

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
        <span>
          Showing live workflow &amp; telemetry aggregates ({data.live_data_origin}) alongside
          synthetic benchmark summaries ({data.eval_data_origin}).
        </span>
        <div className="flex items-center gap-2">
          <Badge variant="indigo">Live Telemetry</Badge>
          <Badge variant="amber">Synthetic Evals Kept Separate</Badge>
        </div>
      </div>

      <section aria-label="Workflow execution overview" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Total Agent Runs"
          value={data.total_runs}
          helper={`Succeeded: ${data.succeeded_runs} · Failed: ${data.failed_runs} · Timed out: ${data.timed_out_runs} · Rejected: ${data.rejected_runs}`}
          tooltip="All persisted AgentRun records within the selected UTC window."
        />
        <StatCard
          label="Workflow Success Rate"
          value={formatPercent(data.workflow_success_rate)}
          tone={
            data.workflow_success_rate === null
              ? 'default'
              : data.workflow_success_rate >= 0.9
                ? 'emerald'
                : 'amber'
          }
          helper={
            data.success_rate_denominator > 0
              ? `Denominator: ${data.succeeded_runs} / ${data.success_rate_denominator} terminal runs (excl. ${data.awaiting_approval_runs} awaiting approval, ${data.running_runs} running)`
              : 'Denominator: 0 terminal runs in window'
          }
          tooltip="Succeeded runs divided by terminal outcomes (succeeded + failed + timed_out + rejected). Pending approvals and running jobs are excluded."
        />
        <StatCard
          label="Latency (Avg / P95)"
          value={formatLatencyMs(data.avg_latency_ms)}
          helper={`P95 latency: ${formatLatencyMs(data.p95_latency_ms)}`}
          tooltip="Calculated across persisted AgentRun records with recorded duration_ms."
        />
        <StatCard
          label="Latest Eval Pass Rate"
          value={formatPercent(data.latest_eval_pass_rate)}
          badge={<Badge variant="amber">Synthetic</Badge>}
          helper={`Eval runs: ${data.completed_eval_runs} completed / ${data.total_eval_runs} total (${data.failed_eval_runs} failed)`}
          tooltip="Case pass rate of the most recent completed offline synthetic evaluation run. Not a live production accuracy score."
        />
      </section>

      <section aria-label="LLM usage and cost overview" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Physical LLM Attempts"
          value={data.physical_llm_attempts}
          helper={`Counted attempts: ${data.total_counted_llm_attempts} · Secondary abandoned: ${data.secondary_abandoned_notifications}`}
          tooltip="Distinct provider calls made by LiteLLMGateway. Secondary abandoned-thread notifications are tracked separately and never double-counted."
        />
        <StatCard
          label="Known Token Usage"
          value={formatNumber(data.known_total_tokens, 'Unknown')}
          helper={`Input: ${formatNumber(data.known_input_tokens, 'Unknown')} · Output: ${formatNumber(data.known_output_tokens, 'Unknown')} · Unknown events: ${data.unknown_token_event_count}`}
          tooltip="Sum of provider-reported or explicitly marked usage events. Missing token data stays Unknown, never zero."
        />
        <StatCard
          label="Estimated Known Cost"
          value={formatEstimatedCostUsd(data.known_cost_usd)}
          helper="Estimated from model rate cards — not an official provider invoice"
          tooltip="Sum of reliably priced LLM usage events only. Failed/timed-out requests with unknown usage may still incur provider charges."
        />
        <StatCard
          label="Cost Coverage Rate"
          value={formatPercent(data.known_cost_coverage_rate)}
          helper={`Known cost events: ${data.known_cost_event_count} · Unknown cost events: ${data.unknown_cost_event_count}`}
          tooltip="Fraction of physical LLM attempts with a known estimated cost."
        />
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Agent Run Status Distribution"
          description="Non-zero status counts across live AgentRun workflows in the selected window."
        >
          <HorizontalBarList
            items={runOutcomeBars}
            barColorClass="bg-indigo-600"
            emptyMessage="No agent runs recorded in this window."
          />
          <p className="mt-4 text-xs text-slate-500">
            Active pending approvals: <span className="font-semibold text-slate-700">{data.awaiting_approval_runs}</span>{' '}
            · Currently running: <span className="font-semibold text-slate-700">{data.running_runs}</span>
          </p>
        </Card>

        <Card
          title="Sanitized Error Categories"
          description="Top sanitized failure categories across AgentRun and LLM usage telemetry."
        >
          <HorizontalBarList
            items={data.error_categories.map((item) => ({
              label: item.error_category,
              value: item.count,
            }))}
            barColorClass="bg-rose-500"
            emptyMessage="No failure error categories recorded in this window."
          />
        </Card>
      </div>
    </div>
  )
}
