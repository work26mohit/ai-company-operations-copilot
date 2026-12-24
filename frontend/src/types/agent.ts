import type { PendingApprovalSummary } from './approval'
import type {
  NormalizedResearchSource,
  ResearchReportOutput,
  ResearchReportStatus,
} from './research'

export type AnswerStatus = 'answered' | 'partial_answer' | 'insufficient_evidence'

export type OperationsStatus =
  | 'completed'
  | 'partial'
  | 'not_found'
  | 'insufficient_info'
  | 'read_only_refusal'
  | 'pending_approval'
  | 'approved_executed'
  | 'rejected'
  | 'cancelled'
  | 'expired'
  | 'approval_failed'
  | 'pending_reconciliation'

export interface BusinessRecordReference {
  reference_id: string
  record_type: 'customer' | 'order' | 'invoice' | 'payment' | 'ticket' | 'refund'
  status: string | null
  summary: string | null
}

export interface CitationReference {
  evidence_id: string
  document_id: string
  document_name: string
  chunk_id: string
  chunk_index: number
  page_number: number | null
  excerpt: string
  retrieval_source: 'vector' | 'keyword' | 'hybrid'
}

export interface ToolExecutionSummary {
  tool_name: string
  status: string
  duration_ms: number
  safe_error_category: string | null
}

export interface TokenUsageSummary {
  input_tokens: number | null
  output_tokens: number | null
  total_tokens: number | null
}

export interface AgentRunRequest {
  message: string
  conversation_id?: string | null
}

export interface AgentRunResponse {
  run_id: string
  conversation_id?: string | null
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
  answer_status?: AnswerStatus | null
  citations?: CitationReference[]
  retrieval_mode?: 'hybrid' | 'vector' | 'keyword' | null
  retrieved_chunk_count?: number | null
  retrieval_duration_ms?: number | null
  generation_duration_ms?: number | null
  operations_status?: OperationsStatus | null
  business_references?: BusinessRecordReference[]
  requires_approval?: boolean
  pending_approval?: PendingApprovalSummary | null
  research_report_id?: string | null
  research_status?: ResearchReportStatus | null
  research_report?: ResearchReportOutput | null
  research_sources?: NormalizedResearchSource[]
  research_source_count?: number | null
  research_citation_count?: number | null
  research_search_attempt_count?: number | null
  research_iteration_count?: number | null
  research_duration_ms?: number | null
  estimated_search_credits?: number | null
  research_stages_completed?: string[]
  guardrail_action?: string | null
  guardrail_reason_code?: string | null
  output_redacted_count?: number | null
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
  retrieval_mode?: string | null
  retrieval_duration_ms?: number | null
  retrieved_candidate_count?: number | null
  selected_evidence_count?: number | null
  citation_count?: number | null
  answer_status?: string | null
  generation_duration_ms?: number | null
  operations_status?: string | null
  business_reference_count?: number | null
  conversation_id?: string | null
  approval_request_id?: string | null
  approval_wait_ms?: number | null
  research_report_id?: string | null
  research_status?: string | null
  search_attempt_count?: number | null
  successful_search_count?: number | null
  failed_search_count?: number | null
  research_iteration_count?: number | null
  research_source_count?: number | null
  research_citation_count?: number | null
  estimated_search_credits?: number | null
  search_duration_ms?: number | null
  guardrail_action?: string | null
  guardrail_reason_code?: string | null
  output_redacted_count?: number | null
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
  action_classification?: 'read_only' | 'approval_required'
  timeout_seconds: number
  tool_category?: 'general' | 'operations' | 'research'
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
  research_configured?: boolean
  research_search_depth?: string
  ai_runtime_status?: string
  supported_intents: string[]
  unavailable_future_intents: string[]
  available_tools: ToolCapabilityRead[]
  limits: Record<string, number>
}
