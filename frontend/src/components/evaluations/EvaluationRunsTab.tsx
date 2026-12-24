import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Loader2, Play, StopCircle } from 'lucide-react'
import { useToast } from '../../context/ToastContext'
import { evaluationService } from '../../services/evaluations/evaluationService'
import type {
  EvalCategory,
  EvalRunStatus,
  EvaluationDatasetRead,
  EvaluationRunRead,
} from '../../types/evaluation'
import { extractApiErrorInfo, extractApiErrorMessage } from '../../utils/errors'
import {
  formatDurationBetween,
  formatLocalDateTime,
  formatPercent,
  isTerminalEvalStatus,
} from '../../utils/evaluationFormat'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import {
  ConfirmDialog,
  CopyIdButton,
  EmptyStateBox,
  ErrorBanner,
  EvalRunStatusBadge,
} from './EvaluationShared'
import { RunComparisonPanel } from './RunComparisonPanel'
import { RunDetailsPanel } from './RunDetailsPanel'

const HISTORY_PAGE_SIZE = 10
const MAX_POLL_ATTEMPTS = 40
const POLL_DELAYS_MS = [1500, 2500, 4000]

function generateIdempotencyKey(datasetName: string): string {
  const rand =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID().slice(0, 12)
      : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
  return `ui-eval-${datasetName.slice(0, 32)}-${rand}`
}

export function EvaluationRunsTab({
  isActiveTab,
}: {
  isActiveTab: boolean
}) {
  const { showToast } = useToast()

  const [datasets, setDatasets] = useState<EvaluationDatasetRead[]>([])
  const [datasetsLoading, setDatasetsLoading] = useState(true)
  const [datasetsError, setDatasetsError] = useState<string | null>(null)

  const [runs, setRuns] = useState<EvaluationRunRead[]>([])
  const [runsTotal, setRunsTotal] = useState(0)
  const [runsOffset, setRunsOffset] = useState(0)
  const [statusFilter, setStatusFilter] = useState<EvalRunStatus | ''>('')
  const [datasetFilter, setDatasetFilter] = useState('')
  const [runsLoading, setRunsLoading] = useState(true)
  const [runsError, setRunsError] = useState<string | null>(null)

  // Start form state
  const [selectedDatasetName, setSelectedDatasetName] = useState('')
  const [selectedCategory, setSelectedCategory] = useState<EvalCategory | ''>('')
  const [selectedKs, setSelectedKs] = useState<number[]>([3, 5, 10])
  const [minPassRate, setMinPassRate] = useState('0.90')
  const [baselineRunId, setBaselineRunId] = useState('')
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  // Active polling state
  const [pollingRun, setPollingRun] = useState<EvaluationRunRead | null>(null)
  const [pollingNotice, setPollingNotice] = useState<string | null>(null)

  // Details, Comparison & Cancel dialog
  const [detailRun, setDetailRun] = useState<EvaluationRunRead | null>(null)
  const [compareRun, setCompareRun] = useState<EvaluationRunRead | null>(null)
  const [cancelTarget, setCancelTarget] = useState<EvaluationRunRead | null>(null)
  const [isCancelling, setIsCancelling] = useState(false)

  // Stable idempotency key per distinct submission intent so retries/double-clicks deduplicate
  const idempotencyKeyRef = useRef<string | null>(null)

  const selectedDataset = useMemo(
    () => datasets.find((d) => d.name === selectedDatasetName) ?? null,
    [datasets, selectedDatasetName],
  )

  const compatibleBaselinesForForm = useMemo(() => {
    if (!selectedDataset) return []
    return runs.filter(
      (r) =>
        r.dataset_id === selectedDataset.id &&
        (r.status === 'completed' || r.status === 'threshold_failed'),
    )
  }, [runs, selectedDataset])

  const loadDatasets = useCallback(async (signal?: AbortSignal) => {
    setDatasetsLoading(true)
    setDatasetsError(null)
    try {
      const resp = await evaluationService.listDatasets(signal)
      if (!signal?.aborted) {
        setDatasets(resp.items)
        setSelectedDatasetName((prev) => prev || resp.items[0]?.name || '')
      }
    } catch (err) {
      if (!signal?.aborted) {
        setDatasetsError(extractApiErrorMessage(err, 'Failed to load evaluation datasets.'))
      }
    } finally {
      if (!signal?.aborted) {
        setDatasetsLoading(false)
      }
    }
  }, [])

  const loadRuns = useCallback(
    async (signal?: AbortSignal) => {
      setRunsLoading(true)
      setRunsError(null)
      try {
        const resp = await evaluationService.listRuns(
          {
            status: statusFilter,
            dataset_name: datasetFilter || undefined,
            limit: HISTORY_PAGE_SIZE,
            offset: runsOffset,
          },
          signal,
        )
        if (!signal?.aborted) {
          setRuns(resp.items)
          setRunsTotal(resp.total)
        }
      } catch (err) {
        if (!signal?.aborted) {
          setRunsError(extractApiErrorMessage(err, 'Failed to load evaluation run history.'))
        }
      } finally {
        if (!signal?.aborted) {
          setRunsLoading(false)
        }
      }
    },
    [statusFilter, datasetFilter, runsOffset],
  )

  useEffect(() => {
    const controller = new AbortController()
    void loadDatasets(controller.signal)
    return () => controller.abort()
  }, [loadDatasets])

  useEffect(() => {
    const controller = new AbortController()
    void loadRuns(controller.signal)
    return () => controller.abort()
  }, [loadRuns])

  // Reset pending idempotency key when user alters form parameters
  useEffect(() => {
    idempotencyKeyRef.current = null
  }, [selectedDatasetName, selectedCategory, selectedKs, minPassRate, baselineRunId])

  // Bounded polling loop that cleanly stops on unmount, tab switch, terminal state, or auth error
  useEffect(() => {
    if (!isActiveTab || !pollingRun || isTerminalEvalStatus(pollingRun.status)) {
      return
    }

    let cancelled = false
    let timerId: number | undefined
    let attempt = 0
    const controller = new AbortController()

    const scheduleNext = () => {
      if (cancelled) return
      if (attempt >= MAX_POLL_ATTEMPTS) {
        setPollingNotice(
          `Stopped polling ${pollingRun.run_identifier} after ${MAX_POLL_ATTEMPTS} checks. Click Refresh to check status.`,
        )
        return
      }
      const delay = POLL_DELAYS_MS[Math.min(attempt, POLL_DELAYS_MS.length - 1)]
      attempt += 1
      timerId = window.setTimeout(() => {
        void pollOnce()
      }, delay)
    }

    const pollOnce = async () => {
      if (cancelled) return
      try {
        const updated = await evaluationService.getRun(pollingRun.id, controller.signal)
        if (cancelled) return
        setPollingRun(updated)
        setRuns((prev) => prev.map((r) => (r.id === updated.id ? updated : r)))
        if (detailRun?.id === updated.id) {
          setDetailRun(updated)
        }
        if (isTerminalEvalStatus(updated.status)) {
          setPollingNotice(null)
          void loadRuns()
          return
        }
        scheduleNext()
      } catch (err) {
        if (cancelled || controller.signal.aborted) return
        const info = extractApiErrorInfo(err)
        if (info.status === 401 || info.status === 403) {
          setPollingNotice('Polling stopped due to authorization expiration.')
          return
        }
        setPollingNotice(`Status check paused: ${info.message}`)
      }
    }

    scheduleNext()
    return () => {
      cancelled = true
      controller.abort()
      if (timerId !== undefined) {
        window.clearTimeout(timerId)
      }
    }
  }, [isActiveTab, pollingRun?.id, pollingRun?.status, detailRun?.id, loadRuns])

  const toggleKValue = (k: number) => {
    setSelectedKs((prev) => {
      if (prev.includes(k)) {
        return prev.length > 1 ? prev.filter((val) => val !== k) : prev
      }
      return [...prev, k].sort((a, b) => a - b)
    })
  }

  const handleStartEvaluation = async (e: FormEvent) => {
    e.preventDefault()
    if (isSubmitting || !selectedDatasetName) {
      return
    }
    const parsedThreshold = Number.parseFloat(minPassRate)
    if (!Number.isFinite(parsedThreshold) || parsedThreshold < 0 || parsedThreshold > 1) {
      setSubmitError('Minimum case pass rate must be between 0.00 and 1.00.')
      return
    }

    setIsSubmitting(true)
    setSubmitError(null)
    setPollingNotice(null)

    if (!idempotencyKeyRef.current) {
      idempotencyKeyRef.current = generateIdempotencyKey(selectedDatasetName)
    }

    try {
      const created = await evaluationService.startRun({
        dataset_name: selectedDatasetName,
        category: selectedCategory || undefined,
        k_values: selectedKs,
        min_case_pass_rate: parsedThreshold,
        baseline_run_id: baselineRunId || undefined,
        idempotency_key: idempotencyKeyRef.current,
        execute_async: true,
      })
      idempotencyKeyRef.current = null
      showToast(`Evaluation ${created.run_identifier} (${created.status})`, 'success')
      setPollingRun(isTerminalEvalStatus(created.status) ? null : created)
      setDetailRun(created)
      setRunsOffset(0)
      void loadRuns()
    } catch (err) {
      setSubmitError(extractApiErrorMessage(err, 'Failed to start offline evaluation run.'))
    } finally {
      setIsSubmitting(false)
    }
  }

  const handleConfirmCancel = async () => {
    if (!cancelTarget || isCancelling) return
    const targetId = cancelTarget.id
    setIsCancelling(true)
    try {
      const updated = await evaluationService.cancelRun(targetId)
      showToast(`Evaluation ${updated.run_identifier}: ${updated.status}`, 'info')
      setPollingRun((prev) => (prev?.id === targetId ? updated : prev))
      setDetailRun((prev) => (prev?.id === targetId ? updated : prev))
      setCancelTarget(null)
      void loadRuns()
    } catch (err) {
      const info = extractApiErrorInfo(err, 'Unable to cancel evaluation run.')
      if (info.status === 409) {
        showToast('Run already reached a terminal state; refreshing status.', 'info')
        try {
          const authoritative = await evaluationService.getRun(targetId)
          setPollingRun((prev) => (prev?.id === targetId ? authoritative : prev))
          setDetailRun((prev) => (prev?.id === targetId ? authoritative : prev))
        } catch {
          // ignore secondary refresh error
        }
        setCancelTarget(null)
        void loadRuns()
      } else {
        showToast(info.message, 'error')
      }
    } finally {
      setIsCancelling(false)
    }
  }

  const totalPages = Math.max(1, Math.ceil(runsTotal / HISTORY_PAGE_SIZE))
  const currentPage = Math.floor(runsOffset / HISTORY_PAGE_SIZE) + 1

  return (
    <div className="space-y-6">
      {/* Dataset Catalog + Start Form */}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Registered Evaluation Datasets"
          description="Versioned synthetic benchmarks loaded from GET /api/v1/evaluations/datasets."
          action={<Badge variant="amber">synthetic_fixture</Badge>}
        >
          {datasetsError ? (
            <ErrorBanner message={datasetsError} onRetry={() => void loadDatasets()} />
          ) : datasetsLoading ? (
            <p className="text-xs text-slate-500">Loading registered evaluation datasets...</p>
          ) : datasets.length === 0 ? (
            <EmptyStateBox
              title="No Datasets Registered"
              description="Synchronize built-in evaluation datasets using the backend CLI before running evaluations."
            />
          ) : (
            <div className="space-y-3">
              {datasets.map((ds) => {
                const isSelected = ds.name === selectedDatasetName
                return (
                  <button
                    key={ds.id}
                    type="button"
                    onClick={() => {
                      setSelectedDatasetName(ds.name)
                      setBaselineRunId('')
                    }}
                    className={`w-full rounded-xl border p-3.5 text-left transition ${
                      isSelected
                        ? 'border-indigo-500 bg-indigo-50/50 ring-1 ring-indigo-500'
                        : 'border-slate-200 bg-white hover:bg-slate-50'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-slate-900">
                        {ds.name}
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Badge variant="indigo">v{ds.version}</Badge>
                        <Badge variant="slate">{ds.category}</Badge>
                        <Badge variant="emerald">{ds.case_count} cases</Badge>
                      </div>
                    </div>
                    <p className="mt-1.5 text-xs text-slate-600">{ds.description}</p>
                    <p className="mt-1.5 font-mono text-[11px] text-slate-400">
                      SHA-256: {ds.checksum_sha256.slice(0, 16)}...
                    </p>
                  </button>
                )
              })}
            </div>
          )}
        </Card>

        <Card
          title="Start Offline Deterministic Evaluation"
          description="Runs offline synthetic benchmarks without paid LLM calls or production data mutations."
          action={<Badge variant="emerald">Offline Mode Only</Badge>}
        >
          <form onSubmit={(e) => void handleStartEvaluation(e)} className="space-y-4">
            <div>
              <label htmlFor="eval-dataset-select" className="block text-xs font-medium text-slate-700">
                Dataset
              </label>
              <select
                id="eval-dataset-select"
                value={selectedDatasetName}
                onChange={(e) => {
                  setSelectedDatasetName(e.target.value)
                  setBaselineRunId('')
                }}
                disabled={datasetsLoading || datasets.length === 0}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900"
              >
                {datasets.map((ds) => (
                  <option key={ds.id} value={ds.name}>
                    {ds.name} (v{ds.version} · {ds.case_count} cases)
                  </option>
                ))}
              </select>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="eval-category-select" className="block text-xs font-medium text-slate-700">
                  Category Filter (Optional)
                </label>
                <select
                  id="eval-category-select"
                  value={selectedCategory}
                  onChange={(e) => setSelectedCategory(e.target.value as EvalCategory | '')}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900"
                >
                  <option value="">All cases in dataset</option>
                  <option value="knowledge">knowledge</option>
                  <option value="operations">operations</option>
                  <option value="research">research</option>
                  <option value="security">security</option>
                </select>
              </div>

              <div>
                <label htmlFor="eval-pass-rate-input" className="block text-xs font-medium text-slate-700">
                  Min Case Pass Rate (0.00 - 1.00)
                </label>
                <input
                  id="eval-pass-rate-input"
                  type="number"
                  min="0"
                  max="1"
                  step="0.05"
                  value={minPassRate}
                  onChange={(e) => setMinPassRate(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900"
                />
              </div>
            </div>

            <div>
              <span className="block text-xs font-medium text-slate-700">
                Retrieval K-Values
              </span>
              <div className="mt-1.5 flex flex-wrap gap-2">
                {[3, 5, 10].map((k) => {
                  const checked = selectedKs.includes(k)
                  return (
                    <label
                      key={k}
                      className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium ${
                        checked
                          ? 'border-indigo-500 bg-indigo-50 text-indigo-700'
                          : 'border-slate-300 bg-white text-slate-700'
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleKValue(k)}
                        className="rounded border-slate-300 text-indigo-600"
                      />
                      K = {k}
                    </label>
                  )
                })}
              </div>
            </div>

            <div>
              <label htmlFor="eval-form-baseline" className="block text-xs font-medium text-slate-700">
                Optional Baseline Run (Same Dataset)
              </label>
              <select
                id="eval-form-baseline"
                value={baselineRunId}
                onChange={(e) => setBaselineRunId(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900"
              >
                <option value="">None</option>
                {compatibleBaselinesForForm.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.run_identifier} (v{r.dataset_version} · {formatPercent(r.case_pass_rate)})
                  </option>
                ))}
              </select>
            </div>

            {submitError && <ErrorBanner message={submitError} />}

            <div className="flex items-center justify-between gap-3 pt-1">
              <span className="text-[11px] text-slate-500">
                Live LLM-as-a-judge remains disabled (EVAL_LLM_JUDGE_ENABLED=false).
              </span>
              <Button
                type="submit"
                isLoading={isSubmitting}
                disabled={datasetsLoading || !selectedDatasetName}
              >
                <Play className="h-4 w-4" />
                Run Offline Evaluation
              </Button>
            </div>
          </form>

          {pollingRun && !isTerminalEvalStatus(pollingRun.status) && (
            <div
              role="status"
              aria-live="polite"
              className="mt-4 flex items-center justify-between gap-3 rounded-xl border border-indigo-200 bg-indigo-50 px-3.5 py-2.5 text-xs text-indigo-900"
            >
              <div className="flex items-center gap-2.5">
                <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
                <span>
                  Executing <span className="font-mono font-semibold">{pollingRun.run_identifier}</span>{' '}
                  ({pollingRun.status}) — indeterminate progress
                </span>
              </div>
              <Button
                type="button"
                variant="danger"
                onClick={() => setCancelTarget(pollingRun)}
                className="py-1 text-xs"
              >
                Cancel
              </Button>
            </div>
          )}

          {pollingNotice && (
            <p className="mt-2 text-xs text-amber-700">{pollingNotice}</p>
          )}
        </Card>
      </div>

      {/* Run History Table */}
      <Card
        title="Evaluation Run History"
        description="Paginated offline evaluation runs persisted in PostgreSQL."
      >
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Filter runs by status"
              value={statusFilter}
              onChange={(e) => {
                setRunsOffset(0)
                setStatusFilter(e.target.value as EvalRunStatus | '')
              }}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-900"
            >
              <option value="">All statuses</option>
              <option value="pending">pending</option>
              <option value="running">running</option>
              <option value="completed">completed</option>
              <option value="threshold_failed">threshold_failed</option>
              <option value="failed">failed</option>
              <option value="cancelled">cancelled</option>
            </select>

            <select
              aria-label="Filter runs by dataset"
              value={datasetFilter}
              onChange={(e) => {
                setRunsOffset(0)
                setDatasetFilter(e.target.value)
              }}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-900"
            >
              <option value="">All datasets</option>
              {datasets.map((ds) => (
                <option key={ds.id} value={ds.name}>
                  {ds.name}
                </option>
              ))}
            </select>
          </div>

          <Button
            type="button"
            variant="secondary"
            isLoading={runsLoading}
            onClick={() => void loadRuns()}
            className="py-1.5 text-xs"
          >
            Refresh History
          </Button>
        </div>

        {runsError ? (
          <ErrorBanner message={runsError} onRetry={() => void loadRuns()} />
        ) : runsLoading && runs.length === 0 ? (
          <p className="text-xs text-slate-500">Loading evaluation runs...</p>
        ) : runs.length === 0 ? (
          <EmptyStateBox
            title="No Evaluation Runs Found"
            description="Start an offline evaluation above or clear active filters."
          />
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">Run ID</th>
                    <th className="py-2 pr-3">Dataset / Version</th>
                    <th className="py-2 pr-3">Mode &amp; Origin</th>
                    <th className="py-2 pr-3">Status</th>
                    <th className="py-2 pr-3">Cases (Pass / Fail / Total)</th>
                    <th className="py-2 pr-3">Pass Rate</th>
                    <th className="py-2 pr-3">Started / Completed</th>
                    <th className="py-2 pr-3">Duration</th>
                    <th className="py-2 pr-3">Trace ID</th>
                    <th className="py-2">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {runs.map((run) => {
                    const isActive = run.status === 'pending' || run.status === 'running'
                    const canCompare =
                      run.status === 'completed' || run.status === 'threshold_failed'
                    return (
                      <tr key={run.id} className="align-top">
                        <td className="py-2.5 pr-3 font-mono font-semibold text-slate-900">
                          {run.run_identifier}
                        </td>
                        <td className="py-2.5 pr-3">
                          <div className="font-mono text-slate-800">
                            {run.dataset_name ?? run.dataset_id}
                          </div>
                          <div className="text-[11px] text-slate-500">v{run.dataset_version}</div>
                        </td>
                        <td className="py-2.5 pr-3">
                          <div className="text-slate-700">{run.eval_mode}</div>
                          <Badge variant="amber">{run.data_origin}</Badge>
                        </td>
                        <td className="py-2.5 pr-3">
                          <EvalRunStatusBadge status={run.status} />
                        </td>
                        <td className="py-2.5 pr-3 text-slate-700">
                          <span className="text-emerald-700">{run.passed_cases}</span> /{' '}
                          <span className="text-rose-700">{run.failed_cases}</span> /{' '}
                          {run.total_cases}
                        </td>
                        <td className="py-2.5 pr-3 font-medium text-slate-900">
                          {formatPercent(run.case_pass_rate, 'N/A')}
                        </td>
                        <td className="py-2.5 pr-3 text-[11px] text-slate-600">
                          <div>Start: {formatLocalDateTime(run.started_at)}</div>
                          <div>End: {formatLocalDateTime(run.completed_at)}</div>
                        </td>
                        <td className="py-2.5 pr-3 text-slate-700">
                          {formatDurationBetween(run.started_at, run.completed_at)}
                        </td>
                        <td className="py-2.5 pr-3">
                          <CopyIdButton value={run.trace_id} label="trace ID" />
                        </td>
                        <td className="py-2.5">
                          <div className="flex flex-wrap gap-1.5">
                            <Button
                              type="button"
                              variant="secondary"
                              onClick={() => setDetailRun(run)}
                              className="px-2.5 py-1 text-xs"
                            >
                              Details
                            </Button>
                            {canCompare && (
                              <Button
                                type="button"
                                variant="secondary"
                                onClick={() => setCompareRun(run)}
                                className="px-2.5 py-1 text-xs"
                              >
                                Compare
                              </Button>
                            )}
                            {isActive && (
                              <Button
                                type="button"
                                variant="danger"
                                onClick={() => setCancelTarget(run)}
                                className="px-2.5 py-1 text-xs"
                              >
                                <StopCircle className="h-3.5 w-3.5" />
                                Cancel
                              </Button>
                            )}
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>

            <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-600">
              <span>
                Page {currentPage} of {totalPages} ({runsTotal} total runs)
              </span>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  disabled={runsOffset === 0}
                  onClick={() => setRunsOffset((o) => Math.max(0, o - HISTORY_PAGE_SIZE))}
                  className="py-1 text-xs"
                >
                  Previous
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={runsOffset + HISTORY_PAGE_SIZE >= runsTotal}
                  onClick={() => setRunsOffset((o) => o + HISTORY_PAGE_SIZE)}
                  className="py-1 text-xs"
                >
                  Next
                </Button>
              </div>
            </div>
          </>
        )}
      </Card>

      {detailRun && (
        <RunDetailsPanel run={detailRun} onClose={() => setDetailRun(null)} />
      )}

      {compareRun && (
        <RunComparisonPanel
          currentRun={compareRun}
          candidateRuns={runs}
          initialBaselineId={compareRun.baseline_run_id}
          onClose={() => setCompareRun(null)}
        />
      )}

      <ConfirmDialog
        open={cancelTarget !== null}
        title="Cancel Evaluation Run?"
        description={`Stop evaluation run ${cancelTarget?.run_identifier ?? ''}? If execution finishes concurrently on the backend, authoritative terminal state will be preserved safely.`}
        confirmLabel="Confirm Cancellation"
        isBusy={isCancelling}
        onConfirm={() => void handleConfirmCancel()}
        onCancel={() => {
          if (!isCancelling) setCancelTarget(null)
        }}
      />
    </div>
  )
}
