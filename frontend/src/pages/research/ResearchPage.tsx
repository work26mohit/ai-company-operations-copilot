import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Clock, RefreshCw, SearchCheck, Send } from 'lucide-react'
import { ResearchReportViewer, researchStatusBadge } from '../../components/research/ResearchReportViewer'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { agentService } from '../../services/agents/agentService'
import { researchService } from '../../services/research/researchService'
import type { AgentCapabilitiesResponse, AgentRunResponse } from '../../types/agent'
import type { ResearchReportDetailResponse, ResearchReportSummaryRead } from '../../types/research'
import { extractApiErrorInfo, extractApiErrorMessage, type ParsedApiError } from '../../utils/errors'

const RESEARCH_EXAMPLES = [
  'Research the main features of LangGraph for stateful AI agents using external sources.',
  'Compare LangGraph and CrewAI for building production stateful AI applications.',
  'Compare PostgreSQL pgvector and FAISS using external technical sources.',
]

export function ResearchPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedReportParam = searchParams.get('report')

  const [capabilities, setCapabilities] = useState<AgentCapabilitiesResponse | null>(null)
  const [history, setHistory] = useState<ResearchReportSummaryRead[]>([])
  const [selectedDetail, setSelectedDetail] = useState<ResearchReportDetailResponse | null>(null)
  const [latestRunResult, setLatestRunResult] = useState<AgentRunResponse | null>(null)

  const [prompt, setPrompt] = useState('')
  const [formError, setFormError] = useState<string | null>(null)
  const [formErrorInfo, setFormErrorInfo] = useState<ParsedApiError | null>(null)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [isLoadingHistory, setIsLoadingHistory] = useState(true)
  const [isLoadingReport, setIsLoadingReport] = useState(false)
  const [isSubmitting, setIsSubmitting] = useState(false)

  const { showToast } = useToast()

  const loadHistoryAndCapabilities = useCallback(async () => {
    setIsLoadingHistory(true)
    setHistoryError(null)
    try {
      const [caps, listRes] = await Promise.all([
        agentService.getCapabilities(),
        researchService.listReports(25, 0),
      ])
      setCapabilities(caps)
      setHistory(listRes.items)
    } catch (err) {
      setHistoryError(extractApiErrorMessage(err, 'Unable to load research history'))
    } finally {
      setIsLoadingHistory(false)
    }
  }, [])

  const loadReportById = useCallback(async (reportId: string) => {
    setIsLoadingReport(true)
    setFormError(null)
    try {
      const detail = await researchService.getReportDetail(reportId)
      setSelectedDetail(detail)
      setLatestRunResult(null)
    } catch (err) {
      setFormError(extractApiErrorMessage(err, 'Unable to load saved research report'))
    } finally {
      setIsLoadingReport(false)
    }
  }, [])

  useEffect(() => {
    void loadHistoryAndCapabilities()
  }, [loadHistoryAndCapabilities])

  useEffect(() => {
    if (selectedReportParam) {
      void loadReportById(selectedReportParam)
    }
  }, [selectedReportParam, loadReportById])

  const handleSelectReport = (reportId: string) => {
    setSearchParams({ report: reportId })
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    const trimmed = prompt.trim()
    if (!trimmed) {
      setFormError('Please enter a research objective before submitting.')
      return
    }
    setIsSubmitting(true)
    setFormError(null)
    setFormErrorInfo(null)
    try {
      const runRes = await agentService.runAgent(trimmed)
      setLatestRunResult(runRes)
      setPrompt('')
      if (runRes.research_report_id) {
        setSearchParams({ report: runRes.research_report_id })
        const detail = await researchService.getReportDetail(runRes.research_report_id)
        setSelectedDetail(detail)
      }
      await loadHistoryAndCapabilities()
      showToast('Research workflow finished', 'success')
    } catch (err) {
      const parsed = extractApiErrorInfo(err, 'Unable to complete research request')
      setFormError(parsed.message)
      setFormErrorInfo(parsed)
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Research Agent</h1>
          <p className="mt-1 text-sm text-slate-600">
            Multi-step LangGraph research with bounded Tavily searches, coverage checks, and
            validated citations.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={capabilities?.research_configured ? 'emerald' : 'amber'}>
            {capabilities?.research_configured
              ? `Tavily Ready (${capabilities.research_search_depth ?? 'basic'})`
              : 'Tavily Unconfigured'}
          </Badge>
          {capabilities?.limits?.research_max_search_calls && (
            <Badge variant="slate">
              Max {capabilities.limits.research_max_search_calls} searches / run
            </Badge>
          )}
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-4">
          <Card
            title="Research History"
            description="Persisted owner-isolated reports"
            action={
              <Button
                type="button"
                variant="secondary"
                onClick={() => void loadHistoryAndCapabilities()}
              >
                <RefreshCw className="h-3.5 w-3.5" />
                Refresh
              </Button>
            }
          >
            {isLoadingHistory ? (
              <p className="text-xs text-slate-500">Loading saved reports...</p>
            ) : historyError ? (
              <p role="alert" className="text-xs text-rose-600">
                {historyError}
              </p>
            ) : history.length === 0 ? (
              <p className="text-xs text-slate-500">
                No research reports saved yet. Submit a research question to generate your first
                evidence-backed report.
              </p>
            ) : (
              <ul className="space-y-2">
                {history.map((item) => {
                  const isActive = item.id === (selectedReportParam ?? selectedDetail?.report.id)
                  const badge = researchStatusBadge(item.status)
                  return (
                    <li key={item.id}>
                      <button
                        type="button"
                        onClick={() => handleSelectReport(item.id)}
                        className={`w-full rounded-lg border p-2.5 text-left text-xs transition ${
                          isActive
                            ? 'border-indigo-400 bg-indigo-50/70'
                            : 'border-slate-200 bg-white hover:border-slate-300'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <Badge variant={badge.variant}>{badge.label}</Badge>
                          <span className="flex items-center gap-1 text-[11px] text-slate-500">
                            <Clock className="h-3 w-3" />
                            {item.source_count} src
                          </span>
                        </div>
                        <p className="mt-1.5 line-clamp-2 font-semibold text-slate-900">
                          {item.title}
                        </p>
                        <p className="mt-1 text-[11px] text-slate-500">
                          {item.search_attempt_count} searches • ~
                          {item.estimated_search_credits.toFixed(1)} est. credits
                        </p>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
          </Card>
        </div>

        <div className="space-y-6 lg:col-span-8">
          <Card
            title="Start Multi-Step Research"
            description="Generates focused questions, runs bounded web searches, and validates SRC-* citations."
          >
            <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
              <div>
                <label htmlFor="research-prompt" className="sr-only">
                  Research objective
                </label>
                <textarea
                  id="research-prompt"
                  rows={3}
                  placeholder="Enter a research topic or technology comparison..."
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  disabled={isSubmitting}
                  className="block w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200 disabled:bg-slate-50"
                />
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-medium text-slate-500">Examples:</span>
                {RESEARCH_EXAMPLES.map((sample) => (
                  <button
                    key={sample}
                    type="button"
                    disabled={isSubmitting}
                    onClick={() => {
                      setPrompt(sample)
                      setFormError(null)
                    }}
                    className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-left text-xs text-slate-700 hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50"
                  >
                    {sample}
                  </button>
                ))}
              </div>

              {formError && (
                <div
                  role="alert"
                  className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm font-medium ${
                    formErrorInfo?.category === 'guardrail'
                      ? 'border-amber-300 bg-amber-50 text-amber-900'
                      : 'border-rose-200 bg-rose-50 text-rose-700'
                  }`}
                >
                  <span>{formError}</span>
                  {formErrorInfo?.canSafeRetry && !isSubmitting && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.preventDefault()
                        void handleSubmit(e as unknown as FormEvent)
                      }}
                      className="rounded bg-white px-2.5 py-1 text-xs font-semibold text-slate-800 shadow-sm ring-1 ring-slate-300 hover:bg-slate-50"
                    >
                      Retry safely
                    </button>
                  )}
                </div>
              )}

              {isSubmitting && (
                <div
                  role="status"
                  className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-xs text-indigo-900"
                >
                  Running multi-step research pipeline (planning queries, searching external
                  sources, evaluating coverage, and verifying citations)...
                </div>
              )}

              <div className="flex items-center justify-between gap-3">
                <span className="text-xs text-slate-500">
                  {prompt.trim().length} / {capabilities?.limits?.max_input_chars ?? 4000} chars
                </span>
                <Button type="submit" isLoading={isSubmitting}>
                  <Send className="h-4 w-4" />
                  {isSubmitting ? 'Researching...' : 'Run Research'}
                </Button>
              </div>
            </form>
          </Card>

          {isLoadingReport ? (
            <Card>
              <p className="text-sm text-slate-500">Loading saved research report...</p>
            </Card>
          ) : selectedDetail ? (
            <Card title="Persisted Research Report">
              <ResearchReportViewer
                report={selectedDetail.report_content}
                sources={selectedDetail.sources}
                reportId={selectedDetail.report.id}
                searchAttempts={selectedDetail.report.search_attempt_count}
                iterations={selectedDetail.report.research_iteration_count}
                durationMs={selectedDetail.report.duration_ms}
                estimatedCredits={selectedDetail.report.estimated_search_credits}
                stagesCompleted={latestRunResult?.research_stages_completed}
              />
            </Card>
          ) : latestRunResult?.research_report ? (
            <Card title="Research Result">
              <ResearchReportViewer
                report={latestRunResult.research_report}
                sources={latestRunResult.research_sources ?? []}
                reportId={latestRunResult.research_report_id}
                searchAttempts={latestRunResult.research_search_attempt_count}
                iterations={latestRunResult.research_iteration_count}
                durationMs={latestRunResult.research_duration_ms}
                estimatedCredits={latestRunResult.estimated_search_credits}
                stagesCompleted={latestRunResult.research_stages_completed}
              />
            </Card>
          ) : latestRunResult ? (
            <Card title="Research Response">
              <div className="whitespace-pre-wrap text-sm text-slate-800">
                {latestRunResult.final_response}
              </div>
            </Card>
          ) : (
            <Card>
              <div className="flex items-center gap-3 py-4 text-sm text-slate-500">
                <SearchCheck className="h-5 w-5 text-slate-400" />
                <span>
                  Submit a new research prompt above or choose a saved report from Research History.
                </span>
              </div>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}
