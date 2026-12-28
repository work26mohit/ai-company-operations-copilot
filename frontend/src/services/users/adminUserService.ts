import type {
  AdminCreateEmployeePayload,
  AdminResetPasswordPayload,
  AdminResetPasswordResponse,
  AdminUserListResponse,
  AdminUserStatusUpdatePayload,
  User,
} from '../../types/auth'
import { apiClient } from '../api/apiClient'

export const adminUserService = {
  async listUsers(params?: {
    search?: string
    status?: 'all' | 'active' | 'inactive'
    limit?: number
    offset?: number
  }): Promise<AdminUserListResponse> {
    const query: Record<string, string | number> = {
      limit: params?.limit ?? 10,
      offset: params?.offset ?? 0,
      status: params?.status ?? 'all',
    }
    if (params?.search && params.search.trim().length > 0) {
      query.search = params.search.trim()
    }
    const response = await apiClient.get<AdminUserListResponse>('/admin/users', { params: query })
    return response.data
  },

  async createEmployee(payload: AdminCreateEmployeePayload): Promise<User> {
    const response = await apiClient.post<User>('/admin/users', payload)
    return response.data
  },

  async updateUserStatus(userId: string, payload: AdminUserStatusUpdatePayload): Promise<User> {
    const response = await apiClient.patch<User>(`/admin/users/${userId}/status`, payload)
    return response.data
  },

  async resetEmployeePassword(
    userId: string,
    payload: AdminResetPasswordPayload,
  ): Promise<AdminResetPasswordResponse> {
    const response = await apiClient.post<AdminResetPasswordResponse>(
      `/admin/users/${userId}/reset-password`,
      payload,
    )
    return response.data
  },
}
