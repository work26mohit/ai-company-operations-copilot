import type {
  AgentPerformanceAnalyticsResponse,
  AnalyticsDateWindowParams,
  LLMUsageAnalyticsResponse,
  LLMUsageEventListResponse,
  OverviewAnalyticsResponse,
  RAGQualityAnalyticsResponse,
  TelemetryEventFilters,
} from '../../types/evaluation'
import { apiClient } from '../api/apiClient'

function buildDateParams(window?: AnalyticsDateWindowParams): Record<string, string> | undefined {
  if (!window) {
    return undefined
  }
  const params: Record<string, string> = {}
  if (window.start_date) {
    params.start_date = window.start_date
  }
  if (window.end_date) {
    params.end_date = window.end_date
  }
  return Object.keys(params).length > 0 ? params : undefined
}

export const analyticsService = {
  async getOverview(
    window?: AnalyticsDateWindowParams,
    signal?: AbortSignal,
  ): Promise<OverviewAnalyticsResponse> {
    const response = await apiClient.get<OverviewAnalyticsResponse>(
      '/evaluations/analytics/overview',
      {
        params: buildDateParams(window),
        signal,
      },
    )
    return response.data
  },

  async getLlmUsage(
    window?: AnalyticsDateWindowParams,
    signal?: AbortSignal,
  ): Promise<LLMUsageAnalyticsResponse> {
    const response = await apiClient.get<LLMUsageAnalyticsResponse>(
      '/evaluations/analytics/llm-usage',
      {
        params: buildDateParams(window),
        signal,
      },
    )
    return response.data
  },

  async getRagQuality(
    window?: AnalyticsDateWindowParams,
    signal?: AbortSignal,
  ): Promise<RAGQualityAnalyticsResponse> {
    const response = await apiClient.get<RAGQualityAnalyticsResponse>(
      '/evaluations/analytics/rag-quality',
      {
        params: buildDateParams(window),
        signal,
      },
    )
    return response.data
  },

  async getAgentPerformance(
    window?: AnalyticsDateWindowParams,
    signal?: AbortSignal,
  ): Promise<AgentPerformanceAnalyticsResponse> {
    const response = await apiClient.get<AgentPerformanceAnalyticsResponse>(
      '/evaluations/analytics/agent-performance',
      {
        params: buildDateParams(window),
        signal,
      },
    )
    return response.data
  },

  async listTelemetryEvents(
    filters: TelemetryEventFilters = {},
    signal?: AbortSignal,
  ): Promise<LLMUsageEventListResponse> {
    const params: Record<string, string | number> = {
      ...(buildDateParams(filters) ?? {}),
      limit: filters.limit ?? 25,
      offset: filters.offset ?? 0,
    }
    if (filters.trace_id?.trim()) params.trace_id = filters.trace_id.trim()
    if (filters.request_id?.trim()) params.request_id = filters.request_id.trim()
    if (filters.agent_run_id?.trim()) params.agent_run_id = filters.agent_run_id.trim()
    if (filters.invocation_id?.trim()) params.invocation_id = filters.invocation_id.trim()
    if (filters.provider?.trim()) params.provider = filters.provider.trim()
    if (filters.model?.trim()) params.model = filters.model.trim()
    if (filters.status) params.status = filters.status

    const response = await apiClient.get<LLMUsageEventListResponse>(
      '/evaluations/telemetry/events',
      {
        params,
        signal,
      },
    )
    return response.data
  },
}
