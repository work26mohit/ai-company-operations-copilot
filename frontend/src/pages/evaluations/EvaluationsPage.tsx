import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Activity,
  BarChart3,
  Bot,
  Cpu,
  DatabaseZap,
  FlaskConical,
  ShieldCheck,
} from 'lucide-react'
import { DateWindowBar } from '../../components/evaluations/DateWindowBar'
import { OverviewTab } from '../../components/evaluations/OverviewTab'
import { LlmUsageTab } from '../../components/evaluations/LlmUsageTab'
import { RagQualityTab } from '../../components/evaluations/RagQualityTab'
import { AgentPerformanceTab } from '../../components/evaluations/AgentPerformanceTab'
import { EvaluationRunsTab } from '../../components/evaluations/EvaluationRunsTab'
import { TracingTab } from '../../components/evaluations/TracingTab'
import { Badge } from '../../components/ui/Badge'
import { analyticsService } from '../../services/evaluations/analyticsService'
import type {
  AgentPerformanceAnalyticsResponse,
  AnalyticsDateWindowParams,
  EvaluationTabKey,
  LLMUsageAnalyticsResponse,
  OverviewAnalyticsResponse,
  RAGQualityAnalyticsResponse,
} from '../../types/evaluation'
import { extractApiErrorMessage } from '../../utils/errors'
import {
  computePresetDateRange,
  type DateRangeSelection,
} from '../../utils/evaluationFormat'

const TABS: {
  key: EvaluationTabKey
  label: string
  icon: typeof BarChart3
}[] = [
  { key: 'overview', label: 'Overview', icon: BarChart3 },
  { key: 'llm-usage', label: 'LLM Usage', icon: Cpu },
  { key: 'rag-quality', label: 'RAG Quality', icon: DatabaseZap },
  { key: 'agent-performance', label: 'Agent Performance', icon: Bot },
  { key: 'runs', label: 'Evaluation Runs', icon: FlaskConical },
  { key: 'tracing', label: 'Tracing', icon: Activity },
]

interface TabDataState<T> {
  data: T | null
  loading: boolean
  error: string | null
  refreshedAt: string | null
}

function initialTabState<T>(): TabDataState<T> {
  return { data: null, loading: false, error: null, refreshedAt: null }
}

export function EvaluationsPage() {
  const [activeTab, setActiveTab] = useState<EvaluationTabKey>('overview')
  const [dateRange, setDateRange] = useState<DateRangeSelection>(() =>
    computePresetDateRange('30d'),
  )
  const [refreshTick, setRefreshTick] = useState(0)

  const [overview, setOverview] = useState<TabDataState<OverviewAnalyticsResponse>>(initialTabState)
  const [llmUsage, setLlmUsage] = useState<TabDataState<LLMUsageAnalyticsResponse>>(initialTabState)
  const [ragQuality, setRagQuality] =
    useState<TabDataState<RAGQualityAnalyticsResponse>>(initialTabState)
  const [agentPerf, setAgentPerf] =
    useState<TabDataState<AgentPerformanceAnalyticsResponse>>(initialTabState)

  const windowParams = useMemo<AnalyticsDateWindowParams>(
    () => ({
      start_date: dateRange.startDate,
      end_date: dateRange.endDate,
    }),
    [dateRange.startDate, dateRange.endDate],
  )

  const fetchActiveAnalyticsTab = useCallback(
    async (tab: EvaluationTabKey, signal: AbortSignal) => {
      const nowIso = new Date().toISOString()
      if (tab === 'overview') {
        setOverview((prev) => ({ ...prev, loading: true, error: null }))
        try {
          const data = await analyticsService.getOverview(windowParams, signal)
          if (!signal.aborted) {
            setOverview({ data, loading: false, error: null, refreshedAt: nowIso })
          }
        } catch (err) {
          if (!signal.aborted) {
            setOverview((prev) => ({
              ...prev,
              loading: false,
              error: extractApiErrorMessage(err, 'Failed to load overview analytics.'),
            }))
          }
        }
      } else if (tab === 'llm-usage') {
        setLlmUsage((prev) => ({ ...prev, loading: true, error: null }))
        try {
          const data = await analyticsService.getLlmUsage(windowParams, signal)
          if (!signal.aborted) {
            setLlmUsage({ data, loading: false, error: null, refreshedAt: nowIso })
          }
        } catch (err) {
          if (!signal.aborted) {
            setLlmUsage((prev) => ({
              ...prev,
              loading: false,
              error: extractApiErrorMessage(err, 'Failed to load LLM usage analytics.'),
            }))
          }
        }
      } else if (tab === 'rag-quality') {
        setRagQuality((prev) => ({ ...prev, loading: true, error: null }))
        try {
          const data = await analyticsService.getRagQuality(windowParams, signal)
          if (!signal.aborted) {
            setRagQuality({ data, loading: false, error: null, refreshedAt: nowIso })
          }
        } catch (err) {
          if (!signal.aborted) {
            setRagQuality((prev) => ({
              ...prev,
              loading: false,
              error: extractApiErrorMessage(err, 'Failed to load RAG quality analytics.'),
            }))
          }
        }
      } else if (tab === 'agent-performance') {
        setAgentPerf((prev) => ({ ...prev, loading: true, error: null }))
        try {
          const data = await analyticsService.getAgentPerformance(windowParams, signal)
          if (!signal.aborted) {
            setAgentPerf({ data, loading: false, error: null, refreshedAt: nowIso })
          }
        } catch (err) {
          if (!signal.aborted) {
            setAgentPerf((prev) => ({
              ...prev,
              loading: false,
              error: extractApiErrorMessage(err, 'Failed to load agent performance analytics.'),
            }))
          }
        }
      }
    },
    [windowParams],
  )

  useEffect(() => {
    if (
      activeTab !== 'overview' &&
      activeTab !== 'llm-usage' &&
      activeTab !== 'rag-quality' &&
      activeTab !== 'agent-performance'
    ) {
      return
    }
    const controller = new AbortController()
    void fetchActiveAnalyticsTab(activeTab, controller.signal)
    return () => controller.abort()
  }, [activeTab, refreshTick, fetchActiveAnalyticsTab])

  const activeRefreshState =
    activeTab === 'overview'
      ? overview
      : activeTab === 'llm-usage'
        ? llmUsage
        : activeTab === 'rag-quality'
          ? ragQuality
          : activeTab === 'agent-performance'
            ? agentPerf
            : null

  const triggerRefresh = useCallback(() => {
    setRefreshTick((t) => t + 1)
  }, [])

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-bold text-slate-900">
              AI Evaluation &amp; Observability
            </h1>
            <Badge variant="indigo">
              <ShieldCheck className="mr-1 h-3 w-3" />
              Admin Only
            </Badge>
          </div>
          <p className="mt-1 text-sm text-slate-600">
            Monitor live LLM usage, RAG retrieval quality, agent routing, offline synthetic
            benchmarks, and trace correlation.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="slate">Langfuse: Disabled</Badge>
          <Badge variant="emerald">Durable Telemetry: Active</Badge>
        </div>
      </header>

      {/* Navigation Tabs */}
      <div
        role="tablist"
        aria-label="Evaluation and analytics sections"
        className="flex flex-wrap gap-1.5 rounded-xl border border-slate-200 bg-white p-1.5 shadow-xs"
      >
        {TABS.map((tab) => {
          const Icon = tab.icon
          const selected = activeTab === tab.key
          return (
            <button
              key={tab.key}
              type="button"
              role="tab"
              id={`eval-tab-${tab.key}`}
              aria-selected={selected}
              aria-controls={`eval-panel-${tab.key}`}
              onClick={() => setActiveTab(tab.key)}
              className={`inline-flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium transition sm:text-sm ${
                selected
                  ? 'bg-indigo-600 text-white shadow-xs'
                  : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
              }`}
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span>{tab.label}</span>
            </button>
          )
        })}
      </div>

      {activeTab !== 'runs' && (
        <DateWindowBar
          selection={dateRange}
          onChange={setDateRange}
          onRefresh={triggerRefresh}
          isLoading={activeRefreshState?.loading ?? false}
          lastRefreshedAt={activeRefreshState?.refreshedAt ?? null}
        />
      )}

      <div
        role="tabpanel"
        id={`eval-panel-${activeTab}`}
        aria-labelledby={`eval-tab-${activeTab}`}
      >
        {activeTab === 'overview' && (
          <OverviewTab
            data={overview.data}
            isLoading={overview.loading}
            error={overview.error}
            onRetry={triggerRefresh}
          />
        )}

        {activeTab === 'llm-usage' && (
          <LlmUsageTab
            data={llmUsage.data}
            isLoading={llmUsage.loading}
            error={llmUsage.error}
            onRetry={triggerRefresh}
          />
        )}

        {activeTab === 'rag-quality' && (
          <RagQualityTab
            data={ragQuality.data}
            isLoading={ragQuality.loading}
            error={ragQuality.error}
            onRetry={triggerRefresh}
          />
        )}

        {activeTab === 'agent-performance' && (
          <AgentPerformanceTab
            data={agentPerf.data}
            isLoading={agentPerf.loading}
            error={agentPerf.error}
            onRetry={triggerRefresh}
          />
        )}

        {activeTab === 'runs' && (
          <EvaluationRunsTab isActiveTab={activeTab === 'runs'} />
        )}

        {activeTab === 'tracing' && (
          <TracingTab windowParams={windowParams} />
        )}
      </div>
    </div>
  )
}

export default EvaluationsPage
