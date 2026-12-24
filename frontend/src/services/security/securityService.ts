import type { ReadinessResponse } from '../../types/auth'
import type { SecurityEventListResponse, SecuritySummaryResponse } from '../../types/security'
import { apiClient } from '../api/apiClient'

export const securityService = {
  async getReadiness(): Promise<ReadinessResponse> {
    const response = await apiClient.get<ReadinessResponse>('/readiness')
    return response.data
  },

  async getSecuritySummary(recentLimit = 10): Promise<SecuritySummaryResponse> {
    const response = await apiClient.get<SecuritySummaryResponse>('/security/summary', {
      params: { recent_limit: recentLimit },
    })
    return response.data
  },

  async listSecurityEvents(limit = 20, offset = 0): Promise<SecurityEventListResponse> {
    const response = await apiClient.get<SecurityEventListResponse>('/security/events', {
      params: { limit, offset },
    })
    return response.data
  },
}
