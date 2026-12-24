export type ResearchReportStatus = 'completed' | 'partial' | 'insufficient_evidence' | 'failed'

export interface NormalizedResearchSource {
  source_id: string
  title: string
  url: string
  canonical_url: string
  domain: string
  content_excerpt: string
  provider_relevance_score: number | null
  published_at: string | null
  retrieved_at: string
  search_query: string
  content_type?: 'search_excerpt'
  source_type?: 'official_docs' | 'academic' | 'government' | 'news_or_blog' | 'web'
}

export interface ResearchPlan {
  objective: string
  research_questions: string[]
  search_queries: string[]
  expected_report_sections: string[]
  requires_new_search: boolean
}

export interface ResearchFinding {
  statement: string
  source_ids: string[]
}

export interface ResearchReportSection {
  heading: string
  content: string
  source_ids: string[]
}

export interface ResearchComparisonRow {
  criterion: string
  details: string[]
  source_ids: string[]
}

export interface ResearchReportOutput {
  title: string
  objective: string
  executive_summary: string
  key_findings: ResearchFinding[]
  sections: ResearchReportSection[]
  comparison: ResearchComparisonRow[]
  conclusion: string
  recommendations: string[]
  limitations: string[]
  unanswered_questions: string[]
  citations: string[]
  status: ResearchReportStatus
}

export interface ResearchSourceRead {
  id: string
  source_reference: string
  title: string
  url: string
  canonical_url: string
  domain: string
  content_excerpt: string
  provider_relevance_score: number | null
  published_at: string | null
  retrieved_at: string | null
  search_query: string
}

export interface ResearchReportSummaryRead {
  id: string
  owner_user_id: string
  conversation_id: string | null
  agent_run_id: string
  title: string
  objective: string
  status: ResearchReportStatus
  executive_summary: string
  search_attempt_count: number
  successful_search_count: number
  failed_search_count: number
  research_iteration_count: number
  source_count: number
  citation_count: number
  estimated_search_credits: number
  estimated_credits_note: string
  duration_ms: number
  created_at: string
  updated_at: string
}

export interface ResearchReportListResponse {
  items: ResearchReportSummaryRead[]
  total: number
  limit: number
  offset: number
}

export interface ResearchReportDetailResponse {
  report: ResearchReportSummaryRead
  report_content: ResearchReportOutput
  research_plan: ResearchPlan
  sources: ResearchSourceRead[]
}

export interface ResearchSourcesListResponse {
  report_id: string
  items: ResearchSourceRead[]
  total: number
}
