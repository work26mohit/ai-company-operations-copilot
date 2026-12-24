import type { PendingApprovalSummary } from './approval'

export type ConversationStatus = 'active' | 'archived'

export interface ConversationRead {
  id: string
  title: string
  status: ConversationStatus
  created_at: string
  updated_at: string
  last_message_at: string | null
  archived_at: string | null
  message_count: number
  has_pending_approval: boolean
}

export interface ConversationListResponse {
  items: ConversationRead[]
  total: number
  limit: number
  offset: number
}

export interface ConversationMessageRead {
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  sequence_number: number
  agent_run_id: string | null
  display_metadata: Record<string, unknown> | null
  created_at: string
}

export interface ConversationDetailResponse {
  conversation: ConversationRead
  messages: ConversationMessageRead[]
  pending_approval: PendingApprovalSummary | null
}
