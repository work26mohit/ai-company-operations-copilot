import { apiClient } from '../api/apiClient'
import type {
  ResearchReportDetailResponse,
  ResearchReportListResponse,
  ResearchSourcesListResponse,
} from '../../types/research'

export const researchService = {
  async listReports(limit = 20, offset = 0): Promise<ResearchReportListResponse> {
    const response = await apiClient.get<ResearchReportListResponse>('/research', {
      params: { limit, offset },
    })
    return response.data
  },

  async getReportDetail(reportId: string): Promise<ResearchReportDetailResponse> {
    const response = await apiClient.get<ResearchReportDetailResponse>(`/research/${reportId}`)
    return response.data
  },

  async getReportSources(reportId: string): Promise<ResearchSourcesListResponse> {
    const response = await apiClient.get<ResearchSourcesListResponse>(
      `/research/${reportId}/sources`,
    )
    return response.data
  },
}
