import type {
  AgentCapabilitiesResponse,
  AgentRunListResponse,
  AgentRunRead,
  AgentRunResponse,
} from '../../types/agent'
import { apiClient } from '../api/apiClient'

export const agentService = {
  async getCapabilities(): Promise<AgentCapabilitiesResponse> {
    const response = await apiClient.get<AgentCapabilitiesResponse>('/agents/capabilities')
    return response.data
  },

  async runAgent(message: string, conversationId?: string | null): Promise<AgentRunResponse> {
    const payload = conversationId ? { message, conversation_id: conversationId } : { message }
    const response = await apiClient.post<AgentRunResponse>('/agents/run', payload, {
      timeout: 130000,
    })
    return response.data
  },

  async listRuns(limit = 10): Promise<AgentRunListResponse> {
    const response = await apiClient.get<AgentRunListResponse>('/agents/runs', {
      params: { limit },
    })
    return response.data
  },

  async getRun(runId: string): Promise<AgentRunRead> {
    const response = await apiClient.get<AgentRunRead>(`/agents/runs/${runId}`)
    return response.data
  },
}
