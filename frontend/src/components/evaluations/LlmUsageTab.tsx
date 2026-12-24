import { Info } from 'lucide-react'
import { Badge } from '../ui/Badge'
import { Card } from '../ui/Card'
import type { LLMUsageAnalyticsResponse } from '../../types/evaluation'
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

export function LlmUsageTab({
  data,
  isLoading,
  error,
  onRetry,
}: {
  data: LLMUsageAnalyticsResponse | null
  isLoading: boolean
  error: string | null
  onRetry: () => void
}) {
  if (isLoading && !data) {
    return <LoadingSkeletonGrid count={6} />
  }

  if (error) {
    return <ErrorBanner message={error} onRetry={onRetry} />
  }

  if (!data) {
    return (
      <EmptyStateBox
        title="LLM Usage Telemetry Unavailable"
        description="Refresh to load provider/model telemetry for the selected UTC window."
      />
    )
  }

  return (
    <div className="space-y-6">
      <div className="rounded-xl border border-indigo-200 bg-indigo-50/70 px-4 py-3 text-xs leading-relaxed text-indigo-900">
        <div className="flex items-start gap-2.5">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
          <div className="space-y-1">
            <p className="font-semibold">
              Telemetry Accounting &amp; Cost Estimation Policy ({data.data_origin})
            </p>
            <p>
              Costs are estimates derived from known usage and configured rates — not actual
              provider invoices. Unknown token counts or costs are reported as{' '}
              <span className="font-semibold">Unknown</span> (never zero). Failed and timed-out
              requests may still incur provider charges. Secondary abandoned-thread notifications (
              {data.secondary_abandoned_notifications}) are excluded from physical attempts (
              {data.physical_attempts}). Historical runs executed prior to Stage 3C durable telemetry
              activation lack `llm_usage_events` rows.
            </p>
          </div>
        </div>
      </div>

      {data.physical_attempts === 0 ? (
        <EmptyStateBox
          title="No Live LLM Usage Recorded in Window"
          description="No LLM usage has been recorded since durable telemetry was enabled. New AI conversations will populate this section."
        />
      ) : (
        <>
          <section aria-label="LLM attempt totals" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Physical Attempts"
              value={data.physical_attempts}
              helper={`Counted: ${data.counted_attempts} · Succeeded: ${data.succeeded_count} · Failed: ${data.failed_count}`}
              tooltip="Actual upstream LLM requests attempted. Excludes duplicate secondary abandoned notifications."
            />
            <StatCard
              label="Retries & Fallbacks"
              value={`${data.retry_count} / ${data.fallback_count}`}
              helper={`Timeouts: ${data.timeout_count} · Rate limited: ${data.rate_limited_count} · Cancelled: ${data.cancelled_count}`}
              tooltip="Retry attempts vs provider fallback attempts across the reporting window."
            />
            <StatCard
              label="Known Total Tokens"
              value={formatNumber(data.known_total_tokens, 'Unknown')}
              helper={`Usage coverage: ${formatPercent(data.known_usage_coverage_rate)} (${data.known_usage_attempts} known / ${data.unknown_token_attempts} unknown)`}
              tooltip="Sum of tokens where provider usage was reported or recorded; unknown token events are not treated as zero."
            />
            <StatCard
              label="Estimated Known Cost"
              value={formatEstimatedCostUsd(data.known_cost_usd)}
              helper={`Cost coverage: ${formatPercent(data.known_cost_coverage_rate)} (${data.known_cost_attempts} known / ${data.unknown_cost_attempts} unknown)`}
              tooltip="Estimated USD cost across known-cost events only."
            />
          </section>

          <Card
            title="Provider & Model Request Volume"
            description="Physical provider attempts grouped by provider and model identifier."
          >
            <HorizontalBarList
              items={data.by_provider_model.map((row) => ({
                label: `${row.provider} / ${row.model}`,
                value: row.physical_attempts,
                sublabel: `Succeeded: ${row.succeeded_attempts} · Retries: ${row.retry_attempts} · Fallbacks: ${row.fallback_attempts} · Timeouts: ${row.timeout_attempts}`,
              }))}
              barColorClass="bg-indigo-600"
            />
          </Card>

          <Card
            title="Provider & Model Breakdown"
            description="Per-attempt reliability, latency, token coverage, and estimated cost by provider/model."
          >
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Provider / Model</th>
                    <th className="py-2 pr-3">Physical</th>
                    <th className="py-2 pr-3">OK / Fail</th>
                    <th className="py-2 pr-3">Retry / Fallback</th>
                    <th className="py-2 pr-3">429 / Timeout / Cancel</th>
                    <th className="py-2 pr-3">Abandoned Notif.</th>
                    <th className="py-2 pr-3">Avg / P95</th>
                    <th className="py-2 pr-3">In / Out / Total Tokens</th>
                    <th className="py-2 pr-3">Est. Cost (Coverage)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.by_provider_model.map((row) => (
                    <tr key={`${row.provider}:${row.model}`}>
                      <td className="py-2.5 pr-3">
                        <div className="font-semibold text-slate-900">{row.provider}</div>
                        <div className="font-mono text-[11px] text-slate-500">{row.model}</div>
                      </td>
                      <td className="py-2.5 pr-3 font-medium text-slate-900">
                        {row.physical_attempts}
                      </td>
                      <td className="py-2.5 pr-3">
                        <span className="text-emerald-700">{row.succeeded_attempts}</span> /{' '}
                        <span className="text-rose-700">{row.failed_attempts}</span>
                      </td>
                      <td className="py-2.5 pr-3">
                        {row.retry_attempts} / {row.fallback_attempts}
                      </td>
                      <td className="py-2.5 pr-3">
                        {row.rate_limited_attempts} / {row.timeout_attempts} /{' '}
                        {row.cancelled_attempts}
                      </td>
                      <td className="py-2.5 pr-3 text-slate-600">
                        {row.secondary_abandoned_notifications}
                      </td>
                      <td className="py-2.5 pr-3 text-slate-700">
                        {formatLatencyMs(row.avg_latency_ms)} / {formatLatencyMs(row.p95_latency_ms)}
                      </td>
                      <td className="py-2.5 pr-3 text-slate-700">
                        {formatNumber(row.known_input_tokens, '—')} /{' '}
                        {formatNumber(row.known_output_tokens, '—')} /{' '}
                        <span className="font-semibold text-slate-900">
                          {formatNumber(row.known_total_tokens, 'Unknown')}
                        </span>
                      </td>
                      <td className="py-2.5 pr-3">
                        <div className="font-medium text-slate-900">
                          {formatEstimatedCostUsd(row.known_cost_usd)}
                        </div>
                        <Badge variant="slate">
                          {formatPercent(row.known_cost_coverage_rate, 'No coverage')}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}
    </div>
  )
}
