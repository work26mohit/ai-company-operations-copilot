export interface SecurityEventRead {
  event_id: string
  request_id: string | null
  agent_run_id: string | null
  user_id: string | null
  event_category: string
  severity: 'low' | 'medium' | 'high' | 'critical' | string
  policy_id: string
  reason_code: string
  action_outcome: string
  route_path: string | null
  duration_ms: number
  created_at: string
}

export interface SecurityEventListResponse {
  items: SecurityEventRead[]
  total: number
}

export interface SecuritySummaryResponse {
  total_events_24h: number
  blocked_requests_24h: number
  rate_limit_events_24h: number
  ai_runtime_status: string
  category_counts: Record<string, number>
  recent_events: SecurityEventRead[]
}
