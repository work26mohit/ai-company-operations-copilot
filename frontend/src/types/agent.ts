export interface ToolExecutionSummary {
  tool_name: string
  status: string
  duration_ms: number
  safe_error_category: string | null
}

export interface TokenUsageSummary {
  input_tokens: number
  output_tokens: number
  total_tokens: number
}

export interface AgentRunRequest {
  message: string
}

export interface AgentRunResponse {
  run_id: string
  final_response: string
  detected_intent: string
  intent_confidence: number | null
  execution_status: string
  actual_provider: string | null
  actual_model: string | null
  fallback_used: boolean
  tool_executions: ToolExecutionSummary[]
  token_usage: TokenUsageSummary
  duration_ms: number
}

export interface ToolExecutionRead {
  id: string
  tool_name: string
  execution_status: string
  duration_ms: number
  safe_error_category: string | null
  created_at: string
}

export interface AgentRunRead {
  id: string
  owner_user_id: string
  request_id: string | null
  workflow_name: string
  detected_intent: string | null
  execution_status: string
  requested_model: string
  actual_provider: string | null
  actual_model: string | null
  fallback_used: boolean
  input_tokens: number | null
  output_tokens: number | null
  total_tokens: number | null
  duration_ms: number | null
  safe_error_category: string | null
  created_at: string
  completed_at: string | null
  tool_executions: ToolExecutionRead[]
}

export interface AgentRunListResponse {
  items: AgentRunRead[]
  total: number
}

export interface ToolCapabilityRead {
  name: string
  description: string
  read_only: boolean
  timeout_seconds: number
}

export interface AgentCapabilitiesResponse {
  workflow_name: string
  active_phase: string
  primary_model: string
  primary_provider: string
  primary_configured: boolean
  fallback_enabled: boolean
  fallback_model: string | null
  fallback_provider: string | null
  fallback_configured: boolean
  supported_intents: string[]
  unavailable_future_intents: string[]
  available_tools: ToolCapabilityRead[]
  limits: Record<string, number>
}
