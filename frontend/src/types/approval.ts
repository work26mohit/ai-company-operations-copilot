export type ApprovalStatus =
  | 'pending'
  | 'approved'
  | 'executing'
  | 'executed'
  | 'rejected'
  | 'cancelled'
  | 'expired'
  | 'failed'

export type ApprovalActionType = 'request_refund' | 'create_support_ticket'
export type ApprovalRiskLevel = 'low' | 'medium' | 'high'

export interface PendingApprovalSummary {
  id: string
  conversation_id: string | null
  agent_run_id: string | null
  action_type: ApprovalActionType
  action_summary: string
  risk_level: ApprovalRiskLevel
  status: ApprovalStatus
  action_payload: Record<string, unknown>
  expires_at: string
  created_at: string
}

export interface ApprovalAuditLogRead {
  id: string
  approval_request_id: string
  actor_user_id: string | null
  event_type: string
  previous_status: string | null
  new_status: string
  details: Record<string, unknown> | null
  created_at: string
}

export interface ApprovalRequestRead {
  id: string
  owner_user_id: string
  requester_email: string | null
  conversation_id: string | null
  agent_run_id: string | null
  action_type: ApprovalActionType
  action_payload: Record<string, unknown>
  action_summary: string
  risk_level: ApprovalRiskLevel
  status: ApprovalStatus
  decision_reason: string | null
  decided_by_user_id: string | null
  decided_by_email: string | null
  decided_at: string | null
  executed_at: string | null
  execution_result_summary: Record<string, unknown> | null
  safe_error_message: string | null
  expires_at: string
  created_at: string
  updated_at: string
}

export interface ApprovalDetailResponse {
  approval: ApprovalRequestRead
  audit_logs: ApprovalAuditLogRead[]
}

export interface ApprovalListResponse {
  items: ApprovalRequestRead[]
  total: number
  limit: number
  offset: number
}

export interface ApprovalDecisionResponse {
  approval: ApprovalRequestRead
  resumed_response: string | null
  agent_run_id: string | null
  conversation_id: string | null
  execution_outcome: string | null
}
