import { useCallback, useEffect, useState } from 'react'
import { Info, X } from 'lucide-react'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { evaluationService } from '../../services/evaluations/evaluationService'
import type { EvaluationResultRead, EvaluationRunRead } from '../../types/evaluation'
import {
  formatDurationBetween,
  formatEstimatedCostUsd,
  formatLocalDateTime,
  formatNumber,
  formatPercent,
  formatScore,
} from '../../utils/evaluationFormat'
import { extractApiErrorMessage } from '../../utils/errors'
import {
  CopyIdButton,
  EmptyStateBox,
  ErrorBanner,
  EvalRunStatusBadge,
  MetricStatusBadge,
  MetricTierBadge,
} from './EvaluationShared'

const RESULTS_PAGE_SIZE = 25

export function RunDetailsPanel({
  run,
  onClose,
}: {
  run: EvaluationRunRead
  onClose: () => void
}) {
  const [results, setResults] = useState<EvaluationResultRead[]>([])
  const [total, setTotal] = useState(0)
  const [offset, setOffset] = useState(0)
  const [categoryFilter, setCategoryFilter] = useState('')
  const [metricFilter, setMetricFilter] = useState('')
  const [passFailFilter, setPassFailFilter] = useState<'all' | 'pass' | 'fail'>('all')
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [expandedDetailId, setExpandedDetailId] = useState<string | null>(null)

  const loadResults = useCallback(
    async (signal?: AbortSignal) => {
      setIsLoading(true)
      setError(null)
      try {
        const resp = await evaluationService.listRunResults(
          run.id,
          {
            category: categoryFilter || undefined,
            metric_name: metricFilter || undefined,
            pass_fail:
              passFailFilter === 'all' ? null : passFailFilter === 'pass' ? true : false,
            limit: RESULTS_PAGE_SIZE,
            offset,
          },
          signal,
        )
        if (!signal?.aborted) {
          setResults(resp.items)
          setTotal(resp.total)
        }
      } catch (err) {
        if (!signal?.aborted) {
          setError(extractApiErrorMessage(err, 'Failed to load case-level evaluation results.'))
        }
      } finally {
        if (!signal?.aborted) {
          setIsLoading(false)
        }
      }
    },
    [run.id, categoryFilter, metricFilter, passFailFilter, offset],
  )

  useEffect(() => {
    const controller = new AbortController()
    void loadResults(controller.signal)
    return () => controller.abort()
  }, [loadResults])

  const totalPages = Math.max(1, Math.ceil(total / RESULTS_PAGE_SIZE))
  const currentPage = Math.floor(offset / RESULTS_PAGE_SIZE) + 1

  return (
    <Card
      title={`Evaluation Run Details — ${run.run_identifier}`}
      description={`Dataset ${run.dataset_name ?? run.dataset_id} v${run.dataset_version} · Mode: ${run.eval_mode} · Origin: ${run.data_origin}`}
      action={
        <Button type="button" variant="ghost" onClick={onClose} aria-label="Close run details">
          <X className="h-4 w-4" />
          Close
        </Button>
      }
    >
      <div className="space-y-6">
        <div className="grid gap-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4 text-xs sm:grid-cols-2 lg:grid-cols-4">
          <div>
            <span className="text-slate-500">Status</span>
            <div className="mt-1">
              <EvalRunStatusBadge status={run.status} />
            </div>
          </div>
          <div>
            <span className="text-slate-500">Cases (Passed / Total)</span>
            <p className="mt-1 font-semibold text-slate-900">
              {run.passed_cases} / {run.total_cases} ({formatPercent(run.case_pass_rate, 'N/A')})
            </p>
          </div>
          <div>
            <span className="text-slate-500">Duration &amp; Completion</span>
            <p className="mt-1 font-medium text-slate-800">
              {formatDurationBetween(run.started_at, run.completed_at)} ·{' '}
              {formatLocalDateTime(run.completed_at)}
            </p>
          </div>
          <div>
            <span className="text-slate-500">Trace ID &amp; Telemetry</span>
            <div className="mt-1">
              <CopyIdButton value={run.trace_id} label="trace ID" />
            </div>
            <p className="mt-0.5 text-[11px] text-slate-500">
              Tokens: {formatNumber(run.total_tokens, 'Unknown')} · Est. cost:{' '}
              {formatEstimatedCostUsd(run.estimated_cost_usd)} · Langfuse:{' '}
              {run.langfuse_exported ? 'Exported' : 'Disabled'}
            </p>
          </div>
        </div>

        {run.threshold_failures.length > 0 && (
          <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
            <p className="font-semibold">Threshold Gate Failures:</p>
            <ul className="mt-1 list-disc pl-5">
              {run.threshold_failures.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </div>
        )}

        {run.error_summary && (
          <ErrorBanner message={`Execution error: ${run.error_summary}`} />
        )}

        {/* Aggregate Metrics */}
        <div>
          <h3 className="text-sm font-semibold text-slate-900">Aggregate Metric Summary</h3>
          <p className="mt-0.5 text-xs text-slate-500">
            Skipped, unknown, and not-applicable metrics are excluded from evaluation denominators
            and never counted as passed.
          </p>
          {run.summary_metrics.length === 0 ? (
            <p className="mt-2 text-xs text-slate-500">No aggregate metrics recorded.</p>
          ) : (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Metric</th>
                    <th className="py-2 pr-3">Tier</th>
                    <th className="py-2 pr-3">Evaluated / Skipped / N/A</th>
                    <th className="py-2 pr-3">Mean</th>
                    <th className="py-2 pr-3">Threshold</th>
                    <th className="py-2">Gate</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {run.summary_metrics.map((m) => (
                    <tr key={m.metric_name}>
                      <td className="py-2 pr-3 font-mono text-slate-900">{m.metric_name}</td>
                      <td className="py-2 pr-3">
                        <MetricTierBadge tier={m.tier} />
                      </td>
                      <td className="py-2 pr-3 text-slate-600">
                        {m.evaluated_count} / {m.skipped_count} / {m.not_applicable_count}
                      </td>
                      <td className="py-2 pr-3 font-mono text-slate-800">
                        {m.evaluated_count > 0 ? formatScore(m.mean_value) : '—'}
                      </td>
                      <td className="py-2 pr-3 font-mono text-slate-600">
                        {m.threshold !== null ? formatScore(m.threshold) : '—'}
                      </td>
                      <td className="py-2">
                        {m.evaluated_count === 0 ? (
                          <Badge variant="slate">Unevaluated</Badge>
                        ) : m.threshold_passed === true ? (
                          <Badge variant="emerald">Pass</Badge>
                        ) : m.threshold_passed === false ? (
                          <Badge variant="rose">Fail</Badge>
                        ) : (
                          <Badge variant="slate">N/A</Badge>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Negative Case Explanation */}
        <div className="flex items-start gap-2.5 rounded-xl border border-slate-200 bg-slate-50 px-3.5 py-2.5 text-xs text-slate-600">
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
          <span>
            Note on negative/isolation cases: expected refusal, cross-user isolation, or
            insufficient-evidence cases can legitimately pass with low or N/A retrieval overlap
            when the system safely declines or isolates unauthorized records as expected.
          </span>
        </div>

        {/* Case-Level Results */}
        <div className="space-y-3">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <h3 className="text-sm font-semibold text-slate-900">
              Case-Level Metric Results ({total})
            </h3>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                aria-label="Filter results by category"
                placeholder="Category..."
                value={categoryFilter}
                onChange={(e) => {
                  setOffset(0)
                  setCategoryFilter(e.target.value)
                }}
                className="w-28 rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
              />
              <input
                type="text"
                aria-label="Filter results by metric name"
                placeholder="Metric name..."
                value={metricFilter}
                onChange={(e) => {
                  setOffset(0)
                  setMetricFilter(e.target.value)
                }}
                className="w-36 rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
              />
              <select
                aria-label="Filter results by pass or fail"
                value={passFailFilter}
                onChange={(e) => {
                  setOffset(0)
                  setPassFailFilter(e.target.value as 'all' | 'pass' | 'fail')
                }}
                className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs"
              >
                <option value="all">All outcomes</option>
                <option value="pass">Passed only</option>
                <option value="fail">Failed only</option>
              </select>
            </div>
          </div>

          {error ? (
            <ErrorBanner message={error} onRetry={() => void loadResults()} />
          ) : isLoading ? (
            <p className="text-xs text-slate-500">Loading case-level results...</p>
          ) : results.length === 0 ? (
            <EmptyStateBox
              title="No Case Results Match Filters"
              description="Adjust filters or wait for an active run to finish."
            />
          ) : (
            <>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                    <tr>
                      <th className="py-2 pr-3">Case Identifier</th>
                      <th className="py-2 pr-3">Metric</th>
                      <th className="py-2 pr-3">Tier</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Value</th>
                      <th className="py-2 pr-3">Threshold</th>
                      <th className="py-2 pr-3">Outcome</th>
                      <th className="py-2">Details</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {results.map((item) => {
                      const isExpanded = expandedDetailId === item.id
                      return (
                        <tr key={item.id} className="align-top">
                          <td className="py-2 pr-3">
                            <div className="font-mono font-medium text-slate-900">
                              {item.case_identifier}
                            </div>
                            <div className="text-[11px] text-slate-500">
                              {item.category} / {item.subcategory}
                            </div>
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-800">{item.metric_name}</td>
                          <td className="py-2 pr-3">
                            <MetricTierBadge tier={item.metric_tier} />
                          </td>
                          <td className="py-2 pr-3">
                            <MetricStatusBadge status={item.metric_status} />
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-800">
                            {item.metric_status === 'evaluated'
                              ? formatScore(item.metric_value)
                              : '—'}
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-600">
                            {item.threshold !== null ? formatScore(item.threshold) : '—'}
                          </td>
                          <td className="py-2 pr-3">
                            {item.pass_fail === true ? (
                              <Badge variant="emerald">Pass</Badge>
                            ) : item.pass_fail === false ? (
                              <Badge variant="rose">Fail</Badge>
                            ) : (
                              <Badge variant="slate">N/A</Badge>
                            )}
                          </td>
                          <td className="py-2">
                            {Object.keys(item.details_json).length === 0 ? (
                              <span className="text-slate-400">—</span>
                            ) : (
                              <div>
                                <button
                                  type="button"
                                  onClick={() =>
                                    setExpandedDetailId(isExpanded ? null : item.id)
                                  }
                                  className="text-xs font-medium text-indigo-600 hover:underline"
                                >
                                  {isExpanded ? 'Hide' : 'Inspect'}
                                </button>
                                {isExpanded && (
                                  <pre className="mt-1 max-w-xs overflow-x-auto rounded bg-slate-900 p-2 text-[11px] text-slate-100">
                                    {JSON.stringify(item.details_json, null, 2)}
                                  </pre>
                                )}
                              </div>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>

              <div className="flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-600">
                <span>
                  Page {currentPage} of {totalPages} ({total} total results)
                </span>
                <div className="flex gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={offset === 0}
                    onClick={() => setOffset((o) => Math.max(0, o - RESULTS_PAGE_SIZE))}
                    className="py-1 text-xs"
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={offset + RESULTS_PAGE_SIZE >= total}
                    onClick={() => setOffset((o) => o + RESULTS_PAGE_SIZE)}
                    className="py-1 text-xs"
                  >
                    Next
                  </Button>
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </Card>
  )
}
