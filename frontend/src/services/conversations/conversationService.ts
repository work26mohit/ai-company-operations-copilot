import type {
  ConversationDetailResponse,
  ConversationListResponse,
  ConversationRead,
} from '../../types/conversation'
import { apiClient } from '../api/apiClient'

export const conversationService = {
  async listConversations(includeArchived = false, limit = 30): Promise<ConversationListResponse> {
    const response = await apiClient.get<ConversationListResponse>('/conversations', {
      params: { include_archived: includeArchived, limit },
    })
    return response.data
  },

  async createConversation(title?: string): Promise<ConversationRead> {
    const response = await apiClient.post<ConversationRead>(
      '/conversations',
      title ? { title } : {},
    )
    return response.data
  },

  async getConversation(conversationId: string, limit = 100): Promise<ConversationDetailResponse> {
    const response = await apiClient.get<ConversationDetailResponse>(
      `/conversations/${conversationId}`,
      { params: { limit } },
    )
    return response.data
  },

  async renameConversation(conversationId: string, title: string): Promise<ConversationRead> {
    const response = await apiClient.patch<ConversationRead>(
      `/conversations/${conversationId}`,
      { title },
    )
    return response.data
  },

  async archiveConversation(conversationId: string): Promise<ConversationRead> {
    const response = await apiClient.post<ConversationRead>(
      `/conversations/${conversationId}/archive`,
      {},
    )
    return response.data
  },
}
