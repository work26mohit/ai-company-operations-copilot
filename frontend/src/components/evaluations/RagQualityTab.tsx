import { AlertTriangle } from 'lucide-react'
import { Badge } from '../ui/Badge'
import { Card } from '../ui/Card'
import type { AggregateMetricSummary, RAGQualityAnalyticsResponse } from '../../types/evaluation'
import {
  formatLatencyMs,
  formatLocalDateTime,
  formatPercent,
  formatScore,
  METRIC_EXPLANATIONS,
} from '../../utils/evaluationFormat'
import {
  EmptyStateBox,
  ErrorBanner,
  HorizontalBarList,
  LoadingSkeletonGrid,
  MetricHelp,
  MetricStatusBadge,
  MetricTierBadge,
  StatCard,
} from './EvaluationShared'

const RETRIEVAL_AT_K_NAMES = [
  'recall_at_3',
  'recall_at_5',
  'recall_at_10',
  'precision_at_3',
  'precision_at_5',
  'precision_at_10',
  'mrr_at_3',
  'mrr_at_5',
  'mrr_at_10',
  'hit_rate_at_3',
  'hit_rate_at_5',
  'hit_rate_at_10',
]

function MetricBreakdownRow({ metric }: { metric: AggregateMetricSummary }) {
  const isDisabledJudge =
    metric.tier === 'llm_judge' && metric.evaluated_count === 0
  const displayStatus =
    isDisabledJudge || (metric.evaluated_count === 0 && metric.skipped_count > 0)
      ? 'skipped'
      : metric.evaluated_count === 0 && metric.not_applicable_count > 0
        ? 'not_applicable'
        : metric.evaluated_count === 0
          ? 'unknown'
          : 'evaluated'

  const explanation = METRIC_EXPLANATIONS[metric.metric_name]

  return (
    <tr>
      <td className="py-2.5 pr-3">
        <div className="flex items-center font-mono text-xs font-medium text-slate-900">
          <span>{metric.metric_name}</span>
          {explanation && <MetricHelp text={explanation} label={metric.metric_name} />}
        </div>
      </td>
      <td className="py-2.5 pr-3">
        <MetricTierBadge tier={metric.tier} />
      </td>
      <td className="py-2.5 pr-3">
        <MetricStatusBadge status={displayStatus} />
      </td>
      <td className="py-2.5 pr-3 font-mono text-xs text-slate-800">
        {metric.evaluated_count > 0 ? formatScore(metric.mean_value) : '— (not evaluated)'}
      </td>
      <td className="py-2.5 pr-3 text-xs text-slate-600">
        {metric.evaluated_count > 0 ? formatPercent(metric.pass_rate, 'N/A') : '—'}
      </td>
      <td className="py-2.5 text-xs text-slate-500">
        {metric.evaluated_count} eval · {metric.not_applicable_count} N/A · {metric.skipped_count}{' '}
        skipped
      </td>
    </tr>
  )
}

export function RagQualityTab({
  data,
  isLoading,
  error,
  onRetry,
}: {
  data: RAGQualityAnalyticsResponse | null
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
        title="RAG Quality Data Unavailable"
        description="Refresh to inspect synthetic RAG evaluation benchmarks and live retrieval telemetry."
      />
    )
  }

  const synth = data.synthetic_evaluation
  const live = data.live_runtime_retrieval
  const retrievalMetrics = synth.metrics.filter((m) => RETRIEVAL_AT_K_NAMES.includes(m.metric_name))
  const otherMetrics = synth.metrics.filter((m) => !RETRIEVAL_AT_K_NAMES.includes(m.metric_name))

  return (
    <div className="space-y-6">
      <div className="rounded-xl border border-amber-200 bg-amber-50/70 px-4 py-3 text-xs leading-relaxed text-amber-950">
        <div className="flex items-start gap-2.5">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
          <div className="space-y-1">
            <p className="font-semibold">
              Synthetic Benchmarks vs. Live Retrieval Telemetry
            </p>
            <p>
              Section A metrics come from offline synthetic fixture runs ({synth.data_origin}) and{' '}
              <span className="font-semibold">must not be interpreted as live production accuracy</span>.
              Lexical-overlap heuristics (`heuristic_groundedness`, `heuristic_answer_relevance`)
              measure surface token overlap only and are not proof of semantic faithfulness. Optional
              Ragas LLM-as-a-judge metrics appear as <span className="font-semibold">Skipped</span>{' '}
              when disabled rather than zero or passed.
            </p>
          </div>
        </div>
      </div>

      {/* Section A: Synthetic Offline Evaluation */}
      <Card
        title="Section A — Synthetic Offline RAG Evaluation"
        description={
          synth.run_id
            ? `Dataset ${synth.dataset_name} v${synth.dataset_version} · Completed ${formatLocalDateTime(synth.completed_at)}`
            : 'No completed synthetic knowledge evaluation run persisted yet.'
        }
        action={<Badge variant="amber">Origin: {synth.data_origin}</Badge>}
      >
        {!synth.run_id ? (
          <EmptyStateBox
            title="No Completed Knowledge Benchmark Yet"
            description="Start an offline evaluation for copilot_knowledge_eval in the Evaluation Runs tab to measure Recall@K, Precision@K, MRR, Hit Rate@K, citation validity, and permission isolation."
          />
        ) : (
          <div className="space-y-6">
            <div className="grid gap-4 sm:grid-cols-3">
              <StatCard
                label="Benchmark Case Pass Rate"
                value={formatPercent(synth.case_pass_rate)}
                tone={synth.case_pass_rate !== null && synth.case_pass_rate >= 0.9 ? 'emerald' : 'amber'}
                helper={`Run status: ${synth.status ?? 'unknown'} · Distinct from mean metric score`}
                tooltip="Percentage of synthetic knowledge cases where every applicable threshold passed."
              />
              <StatCard
                label="Deterministic & Heuristic Metrics"
                value={synth.metrics.filter((m) => m.evaluated_count > 0).length}
                helper="Evaluated metrics with non-empty benchmark denominators"
              />
              <StatCard
                label="Disabled LLM Judge Metrics"
                value={synth.metrics.filter((m) => m.tier === 'llm_judge' && m.evaluated_count === 0).length}
                helper="Ragas metrics explicitly marked Skipped (offline mode)"
              />
            </div>

            {retrievalMetrics.length > 0 && (
              <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-4">
                <h3 className="text-sm font-semibold text-slate-900">
                  Retrieval Quality Across K = 3, 5, 10 (Deterministic)
                </h3>
                <p className="mt-0.5 text-xs text-slate-500">
                  Mean scores across answerable retrieval cases (scale 0.000 to 1.000).
                </p>
                <div className="mt-4">
                  <HorizontalBarList
                    maxOverride={1}
                    barColorClass="bg-indigo-600"
                    items={retrievalMetrics.map((m) => ({
                      label: m.metric_name,
                      value: m.mean_value ?? 0,
                      formattedValue: formatScore(m.mean_value),
                    }))}
                  />
                </div>
              </div>
            )}

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Metric</th>
                    <th className="py-2 pr-3">Tier</th>
                    <th className="py-2 pr-3">Evaluation Status</th>
                    <th className="py-2 pr-3">Mean Value</th>
                    <th className="py-2 pr-3">Case Pass Rate</th>
                    <th className="py-2">Counts</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {retrievalMetrics.map((m) => (
                    <MetricBreakdownRow key={m.metric_name} metric={m} />
                  ))}
                  {otherMetrics.map((m) => (
                    <MetricBreakdownRow key={m.metric_name} metric={m} />
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </Card>

      {/* Section B: Live Runtime Retrieval Telemetry */}
      <Card
        title="Section B — Live Runtime Knowledge Retrieval Telemetry"
        description="Observed hybrid/vector/keyword retrieval counts and latency from live production conversations."
        action={<Badge variant="indigo">Origin: {live.data_origin}</Badge>}
      >
        {live.total_knowledge_runs === 0 ? (
          <EmptyStateBox
            title="No Live Knowledge Assistant Runs in Window"
            description="No live knowledge-assistant AgentRuns were recorded inside this reporting window."
          />
        ) : (
          <div className="space-y-5">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
              <StatCard label="Live Knowledge Runs" value={live.total_knowledge_runs} />
              <StatCard
                label="Avg Retrieval Latency"
                value={formatLatencyMs(live.avg_retrieval_duration_ms)}
              />
              <StatCard
                label="Avg Candidates Retrieved"
                value={
                  live.avg_retrieved_candidates !== null
                    ? live.avg_retrieved_candidates.toFixed(1)
                    : 'Unavailable'
                }
              />
              <StatCard
                label="Avg Selected Evidence"
                value={
                  live.avg_selected_evidence !== null
                    ? live.avg_selected_evidence.toFixed(1)
                    : 'Unavailable'
                }
              />
              <StatCard
                label="Avg Citations Returned"
                value={live.avg_citations !== null ? live.avg_citations.toFixed(1) : 'Unavailable'}
              />
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-600">
                Live Answer Status Breakdown
              </h3>
              <HorizontalBarList
                items={Object.entries(live.answer_status_counts).map(([status, count]) => ({
                  label: status,
                  value: count,
                }))}
                barColorClass="bg-emerald-600"
                emptyMessage="No answer_status values recorded for live knowledge runs."
              />
            </div>
          </div>
        )}
      </Card>
    </div>
  )
}
