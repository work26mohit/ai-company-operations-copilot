import { Badge } from '../ui/Badge'
import { Card } from '../ui/Card'
import type { AgentPerformanceAnalyticsResponse } from '../../types/evaluation'
import {
  formatLatencyMs,
  formatLocalDateTime,
  formatPercent,
  formatScore,
} from '../../utils/evaluationFormat'
import {
  EmptyStateBox,
  ErrorBanner,
  HorizontalBarList,
  LoadingSkeletonGrid,
  StatCard,
} from './EvaluationShared'

const DOMAIN_TITLES: Record<string, string> = {
  operations: 'Operations & HITL Approvals / Checkpoint Recovery',
  research: 'Research Agent & Source Synthesis',
  security: 'Security Guardrails & Isolation',
}

export function AgentPerformanceTab({
  data,
  isLoading,
  error,
  onRetry,
}: {
  data: AgentPerformanceAnalyticsResponse | null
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
        title="Agent Performance Data Unavailable"
        description="Refresh to load workflow routing, tool executions, approvals, and synthetic domain evaluations."
      />
    )
  }

  const approvalEntries = Object.entries(data.approval_status_counts)
  const researchEntries = Object.entries(data.research_status_counts)

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-4 py-2.5 text-xs text-slate-600">
        <span>
          Live workflow routing, tool executions, approvals, and research status ({data.data_origin})
          are separated from offline domain benchmark suites (synthetic_fixture).
        </span>
        <div className="flex items-center gap-2">
          <Badge variant="indigo">Live Agent Activity</Badge>
          <Badge variant="amber">Synthetic Domain Benchmarks</Badge>
        </div>
      </div>

      {/* Live Workflow Routing by Intent */}
      <Card
        title="Workflow Routing & Intent Execution (Live)"
        description="Per-intent execution counts, terminal success rates, timeouts, and average duration."
        action={<Badge variant="indigo">{data.data_origin}</Badge>}
      >
        {data.by_intent.length === 0 ? (
          <EmptyStateBox
            title="No Intent Runs in Reporting Window"
            description="No live AgentRuns were recorded inside the selected UTC date range."
          />
        ) : (
          <div className="space-y-6">
            <HorizontalBarList
              items={data.by_intent.map((item) => ({
                label: item.detected_intent,
                value: item.total_runs,
                sublabel: `Succeeded: ${item.succeeded_runs} · Failed: ${item.failed_runs} · Timed out: ${item.timed_out_runs} · Success rate: ${formatPercent(item.success_rate)}`,
              }))}
              barColorClass="bg-indigo-600"
            />
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Detected Intent</th>
                    <th className="py-2 pr-3">Total Runs</th>
                    <th className="py-2 pr-3">Succeeded</th>
                    <th className="py-2 pr-3">Failed</th>
                    <th className="py-2 pr-3">Timed Out</th>
                    <th className="py-2 pr-3">Success Rate</th>
                    <th className="py-2">Avg Duration</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {data.by_intent.map((row) => (
                    <tr key={row.detected_intent}>
                      <td className="py-2.5 pr-3 font-medium text-slate-900">
                        {row.detected_intent}
                      </td>
                      <td className="py-2.5 pr-3">{row.total_runs}</td>
                      <td className="py-2.5 pr-3 text-emerald-700">{row.succeeded_runs}</td>
                      <td className="py-2.5 pr-3 text-rose-700">{row.failed_runs}</td>
                      <td className="py-2.5 pr-3 text-amber-700">{row.timed_out_runs}</td>
                      <td className="py-2.5 pr-3 font-medium">
                        {formatPercent(row.success_rate)}
                      </td>
                      <td className="py-2.5">{formatLatencyMs(row.avg_duration_ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </Card>

      {/* Tool Execution Metrics */}
      <Card
        title="Controlled Tool Execution Performance (Live)"
        description="Aggregate tool call volumes, success rates, latency, and sanitized error categories (no private arguments shown)."
      >
        {data.tool_metrics.length === 0 ? (
          <EmptyStateBox
            title="No Tool Executions in Reporting Window"
            description="No ToolExecution records were recorded within the selected UTC window."
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                <tr>
                  <th className="py-2 pr-3">Tool Name</th>
                  <th className="py-2 pr-3">Calls</th>
                  <th className="py-2 pr-3">Succeeded</th>
                  <th className="py-2 pr-3">Failed</th>
                  <th className="py-2 pr-3">Success Rate</th>
                  <th className="py-2 pr-3">Avg Latency</th>
                  <th className="py-2">Sanitized Error Categories</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {data.tool_metrics.map((tool) => (
                  <tr key={tool.tool_name}>
                    <td className="py-2.5 pr-3 font-mono font-medium text-slate-900">
                      {tool.tool_name}
                    </td>
                    <td className="py-2.5 pr-3">{tool.total_calls}</td>
                    <td className="py-2.5 pr-3 text-emerald-700">{tool.succeeded_calls}</td>
                    <td className="py-2.5 pr-3 text-rose-700">{tool.failed_calls}</td>
                    <td className="py-2.5 pr-3 font-medium">{formatPercent(tool.success_rate)}</td>
                    <td className="py-2.5 pr-3">{formatLatencyMs(tool.avg_duration_ms)}</td>
                    <td className="py-2.5">
                      {tool.error_categories.length === 0 ? (
                        <span className="text-slate-400">None</span>
                      ) : (
                        <div className="flex flex-wrap gap-1">
                          {tool.error_categories.map((err) => (
                            <Badge key={err.error_category} variant="rose">
                              {err.error_category}: {err.count}
                            </Badge>
                          ))}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {/* Approvals & Research Live Breakdown */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Human-in-the-Loop Approvals (Live)"
          description="Approval request outcomes (approved, rejected, expired, executed, etc.) and average wait time."
        >
          <div className="mb-4">
            <StatCard
              label="Avg Approval Wait Time"
              value={formatLatencyMs(data.avg_approval_wait_ms)}
              helper="Measured separately from active LLM/workflow execution latency"
            />
          </div>
          <HorizontalBarList
            items={approvalEntries.map(([status, count]) => ({ label: status, value: count }))}
            barColorClass="bg-amber-500"
            emptyMessage="No approval requests recorded in this window."
          />
        </Card>

        <Card
          title="Research Agent Executions (Live)"
          description="Research report completion outcomes across live research requests."
        >
          <HorizontalBarList
            items={researchEntries.map(([status, count]) => ({ label: status, value: count }))}
            barColorClass="bg-emerald-600"
            emptyMessage="No live research reports recorded in this window."
          />
        </Card>
      </div>

      {/* Synthetic Domain Evaluation Blocks */}
      <Card
        title="Offline Synthetic Domain Evaluations (Operations/HITL, Research, Security)"
        description="Latest completed benchmark summaries per domain. Synthetic fixture pass rates are never mixed into live SLA totals."
        action={<Badge variant="amber">Origin: synthetic_fixture</Badge>}
      >
        <div className="grid gap-4 lg:grid-cols-3">
          {(['operations', 'research', 'security'] as const).map((domain) => {
            const block = data.synthetic_domain_runs[domain]
            const hasRun = Boolean(block && block.run_id)
            return (
              <div
                key={domain}
                className="flex flex-col justify-between rounded-xl border border-slate-200 bg-slate-50/70 p-4"
              >
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-slate-900 capitalize">{domain}</h3>
                    <Badge variant={hasRun ? 'emerald' : 'slate'}>
                      {hasRun ? formatPercent(block.case_pass_rate) : 'Not Run Yet'}
                    </Badge>
                  </div>
                  <p className="mt-1 text-xs text-slate-500">{DOMAIN_TITLES[domain]}</p>

                  {!hasRun ? (
                    <p className="mt-4 text-xs text-slate-500">
                      Run the {domain} synthetic dataset in the Evaluation Runs tab to populate this
                      summary.
                    </p>
                  ) : (
                    <div className="mt-3 space-y-2">
                      <p className="text-[11px] text-slate-500">
                        {block.dataset_name} v{block.dataset_version} ·{' '}
                        {formatLocalDateTime(block.completed_at)}
                      </p>
                      <ul className="divide-y divide-slate-200/80 text-xs">
                        {block.metrics.slice(0, 6).map((m) => (
                          <li key={m.metric_name} className="flex items-center justify-between py-1.5">
                            <span className="truncate pr-2 font-mono text-[11px] text-slate-700">
                              {m.metric_name}
                            </span>
                            <span className="shrink-0 font-mono font-semibold text-slate-900">
                              {m.evaluated_count > 0 ? formatScore(m.mean_value) : 'Skipped'}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </Card>
    </div>
  )
}
