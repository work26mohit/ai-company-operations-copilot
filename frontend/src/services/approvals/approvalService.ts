import type {
  ApprovalDecisionResponse,
  ApprovalDetailResponse,
  ApprovalListResponse,
} from '../../types/approval'
import { apiClient } from '../api/apiClient'

export const approvalService = {
  async listApprovals(statusFilter?: string, limit = 40): Promise<ApprovalListResponse> {
    const response = await apiClient.get<ApprovalListResponse>('/approvals', {
      params: { ...(statusFilter ? { status: statusFilter } : {}), limit },
    })
    return response.data
  },

  async getApprovalDetail(approvalId: string): Promise<ApprovalDetailResponse> {
    const response = await apiClient.get<ApprovalDetailResponse>(`/approvals/${approvalId}`)
    return response.data
  },

  async approveRequest(approvalId: string, reason?: string): Promise<ApprovalDecisionResponse> {
    const response = await apiClient.post<ApprovalDecisionResponse>(
      `/approvals/${approvalId}/approve`,
      reason ? { reason } : {},
      { timeout: 65000 },
    )
    return response.data
  },

  async rejectRequest(approvalId: string, reason?: string): Promise<ApprovalDecisionResponse> {
    const response = await apiClient.post<ApprovalDecisionResponse>(
      `/approvals/${approvalId}/reject`,
      reason ? { reason } : {},
      { timeout: 65000 },
    )
    return response.data
  },

  async cancelRequest(approvalId: string, reason?: string): Promise<ApprovalDecisionResponse> {
    const response = await apiClient.post<ApprovalDecisionResponse>(
      `/approvals/${approvalId}/cancel`,
      reason ? { reason } : {},
      { timeout: 65000 },
    )
    return response.data
  },

  async recoverRequest(approvalId: string): Promise<ApprovalDecisionResponse> {
    const response = await apiClient.post<ApprovalDecisionResponse>(
      `/approvals/${approvalId}/recover`,
      {},
      { timeout: 65000 },
    )
    return response.data
  },
}
