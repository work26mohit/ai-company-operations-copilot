import type {
  EvalRunStatus,
  EvaluationComparisonResponse,
  EvaluationDatasetListResponse,
  EvaluationResultListResponse,
  EvaluationRunCreateRequest,
  EvaluationRunListResponse,
  EvaluationRunRead,
} from '../../types/evaluation'
import { apiClient } from '../api/apiClient'

export interface ListEvaluationRunsParams {
  status?: EvalRunStatus | ''
  dataset_name?: string
  limit?: number
  offset?: number
}

export interface ListEvaluationResultsParams {
  category?: string
  metric_name?: string
  pass_fail?: boolean | null
  limit?: number
  offset?: number
}

export const evaluationService = {
  async listDatasets(signal?: AbortSignal): Promise<EvaluationDatasetListResponse> {
    const response = await apiClient.get<EvaluationDatasetListResponse>('/evaluations/datasets', {
      signal,
    })
    return response.data
  },

  async listRuns(
    params: ListEvaluationRunsParams = {},
    signal?: AbortSignal,
  ): Promise<EvaluationRunListResponse> {
    const query: Record<string, string | number> = {
      limit: params.limit ?? 10,
      offset: params.offset ?? 0,
    }
    if (params.status) {
      query.status = params.status
    }
    if (params.dataset_name && params.dataset_name.trim().length > 0) {
      query.dataset_name = params.dataset_name.trim()
    }
    const response = await apiClient.get<EvaluationRunListResponse>('/evaluations/runs', {
      params: query,
      signal,
    })
    return response.data
  },

  async startRun(
    payload: EvaluationRunCreateRequest,
    signal?: AbortSignal,
  ): Promise<EvaluationRunRead> {
    const response = await apiClient.post<EvaluationRunRead>('/evaluations/runs', payload, {
      signal,
    })
    return response.data
  },

  async getRun(runId: string, signal?: AbortSignal): Promise<EvaluationRunRead> {
    const response = await apiClient.get<EvaluationRunRead>(`/evaluations/runs/${runId}`, {
      signal,
    })
    return response.data
  },

  async listRunResults(
    runId: string,
    params: ListEvaluationResultsParams = {},
    signal?: AbortSignal,
  ): Promise<EvaluationResultListResponse> {
    const query: Record<string, string | number | boolean> = {
      limit: params.limit ?? 25,
      offset: params.offset ?? 0,
    }
    if (params.category && params.category.trim().length > 0) {
      query.category = params.category.trim()
    }
    if (params.metric_name && params.metric_name.trim().length > 0) {
      query.metric_name = params.metric_name.trim()
    }
    if (params.pass_fail !== null && params.pass_fail !== undefined) {
      query.pass_fail = params.pass_fail
    }
    const response = await apiClient.get<EvaluationResultListResponse>(
      `/evaluations/runs/${runId}/results`,
      {
        params: query,
        signal,
      },
    )
    return response.data
  },

  async cancelRun(runId: string): Promise<EvaluationRunRead> {
    const response = await apiClient.post<EvaluationRunRead>(`/evaluations/runs/${runId}/cancel`)
    return response.data
  },

  async compareRuns(
    runId: string,
    baselineRunId: string,
    signal?: AbortSignal,
  ): Promise<EvaluationComparisonResponse> {
    const response = await apiClient.get<EvaluationComparisonResponse>(
      `/evaluations/runs/${runId}/compare/${baselineRunId}`,
      { signal },
    )
    return response.data
  },
}
