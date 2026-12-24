import { useEffect, useMemo, useState } from 'react'
import { X } from 'lucide-react'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { evaluationService } from '../../services/evaluations/evaluationService'
import type { EvaluationComparisonResponse, EvaluationRunRead } from '../../types/evaluation'
import { formatPercent, formatScore } from '../../utils/evaluationFormat'
import { extractApiErrorMessage } from '../../utils/errors'
import { EmptyStateBox, ErrorBanner } from './EvaluationShared'

function DeltaStatusBadge({ status }: { status: 'improved' | 'regressed' | 'unchanged' | 'unknown' }) {
  switch (status) {
    case 'improved':
      return <Badge variant="emerald">Improved</Badge>
    case 'regressed':
      return <Badge variant="rose">Regressed</Badge>
    case 'unchanged':
      return <Badge variant="slate">Unchanged</Badge>
    case 'unknown':
      return <Badge variant="amber">Unavailable</Badge>
  }
}

function formatDelta(delta: number | null): string {
  if (delta === null || !Number.isFinite(delta)) {
    return '—'
  }
  const sign = delta > 0 ? '+' : ''
  return `${sign}${delta.toFixed(4)}`
}

export function RunComparisonPanel({
  currentRun,
  candidateRuns,
  initialBaselineId,
  onClose,
}: {
  currentRun: EvaluationRunRead
  candidateRuns: EvaluationRunRead[]
  initialBaselineId?: string | null
  onClose: () => void
}) {
  const compatibleBaselines = useMemo(
    () =>
      candidateRuns.filter(
        (r) =>
          r.id !== currentRun.id &&
          r.dataset_id === currentRun.dataset_id &&
          (r.status === 'completed' || r.status === 'threshold_failed'),
      ),
    [candidateRuns, currentRun.id, currentRun.dataset_id],
  )

  const [selectedBaselineId, setSelectedBaselineId] = useState<string>(
    () =>
      (initialBaselineId &&
        compatibleBaselines.some((b) => b.id === initialBaselineId) &&
        initialBaselineId) ||
      compatibleBaselines[0]?.id ||
      '',
  )
  const [comparison, setComparison] = useState<EvaluationComparisonResponse | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!selectedBaselineId) {
      setComparison(null)
      return
    }
    const controller = new AbortController()
    const runCompare = async () => {
      setIsLoading(true)
      setError(null)
      try {
        const resp = await evaluationService.compareRuns(
          currentRun.id,
          selectedBaselineId,
          controller.signal,
        )
        if (!controller.signal.aborted) {
          setComparison(resp)
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setComparison(null)
          setError(extractApiErrorMessage(err, 'Failed to compare evaluation runs.'))
        }
      } finally {
        if (!controller.signal.aborted) {
          setIsLoading(false)
        }
      }
    }
    void runCompare()
    return () => controller.abort()
  }, [currentRun.id, selectedBaselineId])

  const selectedBaseline = compatibleBaselines.find((b) => b.id === selectedBaselineId) ?? null
  const configMismatch =
    selectedBaseline !== null &&
    JSON.stringify(selectedBaseline.k_values) !== JSON.stringify(currentRun.k_values)

  const improvedCount =
    comparison?.metric_deltas.filter((d) => d.status === 'improved').length ?? 0
  const regressedCount =
    comparison?.metric_deltas.filter((d) => d.status === 'regressed').length ?? 0
  const unchangedCount =
    comparison?.metric_deltas.filter((d) => d.status === 'unchanged').length ?? 0
  const unavailableCount =
    comparison?.metric_deltas.filter((d) => d.status === 'unknown').length ?? 0

  return (
    <Card
      title={`Baseline Comparison — ${currentRun.run_identifier}`}
      description={`Dataset ${currentRun.dataset_name ?? currentRun.dataset_id} · Only completed/threshold-failed runs on the same dataset are directly comparable.`}
      action={
        <Button type="button" variant="ghost" onClick={onClose} aria-label="Close comparison">
          <X className="h-4 w-4" />
          Close
        </Button>
      }
    >
      <div className="space-y-5">
        {compatibleBaselines.length === 0 ? (
          <EmptyStateBox
            title="No Compatible Baseline Run Available"
            description="At least two completed or threshold-failed runs on the same dataset are required for comparison. Runs from different datasets cannot be compared directly."
          />
        ) : (
          <>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex flex-wrap items-center gap-2">
                <label htmlFor="baseline-select" className="text-xs font-medium text-slate-700">
                  Compare against baseline:
                </label>
                <select
                  id="baseline-select"
                  value={selectedBaselineId}
                  onChange={(e) => setSelectedBaselineId(e.target.value)}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-900"
                >
                  {compatibleBaselines.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.run_identifier} (v{b.dataset_version} · {formatPercent(b.case_pass_rate)})
                    </option>
                  ))}
                </select>
              </div>
              {comparison && (
                <Badge variant="amber">Origin: {comparison.data_origin}</Badge>
              )}
            </div>

            {comparison && comparison.current_dataset_version !== comparison.baseline_dataset_version && (
              <div role="note" className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                Dataset version changed between runs: baseline v{comparison.baseline_dataset_version} vs
                current v{comparison.current_dataset_version}. Interpret deltas accordingly.
              </div>
            )}

            {configMismatch && selectedBaseline && (
              <div role="note" className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                K-value configurations differ: baseline [{selectedBaseline.k_values.join(', ')}] vs
                current [{currentRun.k_values.join(', ')}].
              </div>
            )}

            {error ? (
              <ErrorBanner message={error} />
            ) : isLoading ? (
              <p className="text-xs text-slate-500">Computing comparison deltas...</p>
            ) : comparison ? (
              <div className="space-y-4">
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <p className="text-[11px] uppercase text-slate-500">Current Pass Rate</p>
                    <p className="mt-1 text-lg font-semibold text-slate-900">
                      {formatPercent(comparison.current_case_pass_rate)}
                    </p>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <p className="text-[11px] uppercase text-slate-500">Baseline Pass Rate</p>
                    <p className="mt-1 text-lg font-semibold text-slate-900">
                      {formatPercent(comparison.baseline_case_pass_rate)}
                    </p>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <p className="text-[11px] uppercase text-slate-500">Pass Rate Delta</p>
                    <p className="mt-1 font-mono text-lg font-semibold text-slate-900">
                      {formatDelta(comparison.pass_rate_delta)}
                    </p>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <p className="text-[11px] uppercase text-slate-500">Improved / Regressed</p>
                    <p className="mt-1 text-lg font-semibold">
                      <span className="text-emerald-700">{improvedCount}</span> /{' '}
                      <span className="text-rose-700">{regressedCount}</span>
                    </p>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <p className="text-[11px] uppercase text-slate-500">Unchanged / Unavailable</p>
                    <p className="mt-1 text-lg font-semibold text-slate-800">
                      {unchangedCount} / {unavailableCount}
                    </p>
                  </div>
                </div>

                {comparison.regressions.length > 0 && (
                  <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900">
                    <p className="font-semibold">Detected Regressions:</p>
                    <ul className="mt-1 list-disc pl-5">
                      {comparison.regressions.map((reg) => (
                        <li key={reg}>{reg}</li>
                      ))}
                    </ul>
                  </div>
                )}

                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                      <tr>
                        <th className="py-2 pr-3">Metric</th>
                        <th className="py-2 pr-3">Baseline Mean</th>
                        <th className="py-2 pr-3">Current Mean</th>
                        <th className="py-2 pr-3">Difference</th>
                        <th className="py-2">Comparison Status</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {comparison.metric_deltas.map((delta) => (
                        <tr key={delta.metric_name}>
                          <td className="py-2 pr-3 font-mono text-slate-900">
                            {delta.metric_name}
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-600">
                            {formatScore(delta.baseline_mean)}
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-800">
                            {formatScore(delta.current_mean)}
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-900">
                            {formatDelta(delta.delta)}
                          </td>
                          <td className="py-2">
                            <DeltaStatusBadge status={delta.status} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            ) : null}
          </>
        )}
      </div>
    </Card>
  )
}
