import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { agentService } from '../services/agents/agentService'
import { authService } from '../services/auth/authService'
import { conversationService } from '../services/conversations/conversationService'
import { researchService } from '../services/research/researchService'
import { setAccessToken } from '../services/auth/tokenStore'
import type { AgentCapabilitiesResponse, AgentRunResponse } from '../types/agent'
import type { User } from '../types/auth'
import type { ResearchReportDetailResponse } from '../types/research'

vi.mock('../services/auth/authService', () => ({
  authService: {
    register: vi.fn(),
    login: vi.fn(),
    restoreSession: vi.fn(),
    logout: vi.fn(),
    getMe: vi.fn(),
    listUsers: vi.fn(),
    getHealth: vi.fn(),
  },
}))

vi.mock('../services/agents/agentService', () => ({
  agentService: {
    getCapabilities: vi.fn(),
    runAgent: vi.fn(),
    listRuns: vi.fn(),
    getRun: vi.fn(),
  },
}))

vi.mock('../services/research/researchService', () => ({
  researchService: {
    listReports: vi.fn(),
    getReportDetail: vi.fn(),
    getReportSources: vi.fn(),
  },
}))

vi.mock('../services/conversations/conversationService', () => ({
  conversationService: {
    listConversations: vi.fn(),
    createConversation: vi.fn(),
    getConversation: vi.fn(),
    renameConversation: vi.fn(),
    archiveConversation: vi.fn(),
  },
}))

const mockedAuth = vi.mocked(authService)
const mockedAgent = vi.mocked(agentService)
const mockedResearch = vi.mocked(researchService)
const mockedConv = vi.mocked(conversationService)

const TEST_USER: User = {
  id: '11111111-1111-1111-1111-111111111111',
  email: 'alex@company.com',
  full_name: 'Alex Morgan',
  role: 'employee',
  is_active: true,
  created_at: '2026-12-16T00:00:00Z',
  updated_at: '2026-12-16T00:00:00Z',
}

const CAPS: AgentCapabilitiesResponse = {
  workflow_name: 'copilot_foundation',
  active_phase: 'Phase 7',
  primary_model: 'gemini/gemini-3.5-flash-lite',
  primary_provider: 'gemini',
  primary_configured: true,
  fallback_enabled: true,
  fallback_model: 'groq/openai/gpt-oss-20b',
  fallback_provider: 'groq',
  fallback_configured: true,
  research_configured: true,
  research_search_depth: 'basic',
  supported_intents: ['general', 'knowledge', 'operations', 'research'],
  unavailable_future_intents: [],
  available_tools: [],
  limits: { max_input_chars: 4000, research_max_search_calls: 4 },
}

const DETAIL_REPORT: ResearchReportDetailResponse = {
  report: {
    id: 'rep-111',
    owner_user_id: TEST_USER.id,
    conversation_id: null,
    agent_run_id: 'run-111',
    title: 'LangGraph State Management Report',
    objective: 'Research LangGraph state checkpoints',
    status: 'partial',
    executive_summary: 'LangGraph provides durable checkpoints backed by Postgres.',
    search_attempt_count: 2,
    successful_search_count: 2,
    failed_search_count: 0,
    research_iteration_count: 1,
    source_count: 2,
    citation_count: 1,
    estimated_search_credits: 2.0,
    estimated_credits_note: 'Estimated ~1.0 per basic search.',
    duration_ms: 4200,
    created_at: '2026-12-16T10:00:00Z',
    updated_at: '2026-12-16T10:00:00Z',
  },
  report_content: {
    title: 'LangGraph State Management Report',
    objective: 'Research LangGraph state checkpoints',
    executive_summary: 'LangGraph provides durable checkpoints backed by Postgres.',
    key_findings: [
      { statement: 'Supports AsyncPostgresSaver checkpoints.', source_ids: ['SRC-1'] },
    ],
    sections: [
      {
        heading: 'Checkpointing',
        content: 'Threads persist step snapshots across restarts.',
        source_ids: ['SRC-1'],
      },
    ],
    comparison: [
      {
        criterion: 'Persistence',
        details: ['PostgreSQL Checkpointer', 'Thread-based resume'],
        source_ids: ['SRC-1'],
      },
    ],
    conclusion: 'Well-suited for human-in-the-loop workflows.',
    recommendations: ['Use connection pooling cleanly.'],
    limitations: ['Based on search-result excerpts only.'],
    unanswered_questions: ['Enterprise SLA details unavailable.'],
    citations: ['SRC-1'],
    status: 'partial',
  },
  research_plan: {
    objective: 'Research LangGraph state checkpoints',
    research_questions: ['How does state persistence work?'],
    search_queries: ['langgraph checkpoints postgres'],
    expected_report_sections: ['Checkpointing'],
    requires_new_search: true,
  },
  sources: [
    {
      id: 'src-row-1',
      source_reference: 'SRC-1',
      title: 'LangGraph Official Persistence Docs',
      url: 'https://langchain-ai.github.io/langgraph/concepts/persistence/',
      canonical_url: 'https://langchain-ai.github.io/langgraph/concepts/persistence/',
      domain: 'langchain-ai.github.io',
      content_excerpt: 'LangGraph supports thread-level checkpoints.',
      provider_relevance_score: 0.94,
      published_at: null,
      retrieved_at: '2026-12-16T10:00:00Z',
      search_query: 'langgraph checkpoints postgres',
    },
    {
      id: 'src-row-2',
      source_reference: 'SRC-2',
      title: 'Unsafe Link Should Not Be Anchor',
      url: 'javascript:alert(1)',
      canonical_url: 'https://invalid.example.com',
      domain: 'invalid.example.com',
      content_excerpt: 'Filtered safely at render time.',
      provider_relevance_score: null,
      published_at: null,
      retrieved_at: null,
      search_query: 'langgraph checkpoints postgres',
    },
  ],
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  )
}

describe('Phase 7 Research Agent UI', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setAccessToken('valid-token')
    mockedAuth.restoreSession.mockResolvedValue({
      access_token: 'valid-token',
      token_type: 'bearer',
      expires_in: 900,
      user: TEST_USER,
    })
    mockedAuth.getMe.mockResolvedValue(TEST_USER)
    mockedAgent.getCapabilities.mockResolvedValue(CAPS)
    mockedResearch.listReports.mockResolvedValue({
      items: [DETAIL_REPORT.report],
      total: 1,
      limit: 25,
      offset: 0,
    })
    mockedResearch.getReportDetail.mockResolvedValue(DETAIL_REPORT)
    mockedConv.listConversations.mockResolvedValue({ items: [], total: 0, limit: 30, offset: 0 })
    mockedAgent.listRuns.mockResolvedValue({ items: [], total: 0 })
  })

  it('navigates to /research, submits research prompt, and renders report with safe links and partial notice', async () => {
    const user = userEvent.setup()
    const runResult: AgentRunResponse = {
      run_id: 'run-111',
      final_response: 'Report ready',
      detected_intent: 'research',
      intent_confidence: 0.96,
      execution_status: 'completed',
      actual_provider: 'gemini',
      actual_model: 'gemini/gemini-3.5-flash-lite',
      fallback_used: false,
      tool_executions: [],
      token_usage: { input_tokens: 50, output_tokens: 40, total_tokens: 90 },
      duration_ms: 4200,
      research_report_id: 'rep-111',
      research_status: 'partial',
      research_report: DETAIL_REPORT.report_content,
      research_sources: [],
      research_source_count: 2,
      research_citation_count: 1,
      research_search_attempt_count: 2,
      research_iteration_count: 1,
      research_duration_ms: 4200,
      estimated_search_credits: 2.0,
      research_stages_completed: ['Planning research', 'Searching external sources'],
    }
    mockedAgent.runAgent.mockResolvedValue(runResult)

    renderAt('/research')

    expect(await screen.findByText(/Tavily Ready/i)).toBeInTheDocument()
    const navLink = screen.getByRole('link', { name: /Research Agent/i })
    expect(navLink).toHaveAttribute('href', '/research')

    // History item loads persisted report on click
    const histBtn = await screen.findByRole('button', {
      name: /LangGraph State Management Report/i,
    })
    await user.click(histBtn)

    expect(await screen.findByText(/Partial Report:/i)).toBeInTheDocument()
    expect(screen.getByText(/Supports AsyncPostgresSaver checkpoints\./i)).toBeInTheDocument()
    expect(screen.getByText(/PostgreSQL Checkpointer/i)).toBeInTheDocument()

    // Safe external link vs blocked javascript: URI
    const safeAnchor = screen.getByRole('link', { name: /LangGraph Official Persistence Docs/i })
    expect(safeAnchor).toHaveAttribute('target', '_blank')
    expect(safeAnchor).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.queryByRole('link', { name: /Unsafe Link Should Not Be Anchor/i })).not.toBeInTheDocument()
    expect(screen.getByText('Unsafe Link Should Not Be Anchor')).toBeInTheDocument()

    // Submit a new prompt
    await user.type(screen.getByLabelText(/Research objective/i), 'Compare LangGraph and CrewAI')
    await user.click(screen.getByRole('button', { name: /Run Research/i }))
    expect(mockedAgent.runAgent).toHaveBeenCalledWith('Compare LangGraph and CrewAI')
  })

  it('displays provider error cleanly and validates empty input', async () => {
    const user = userEvent.setup()
    mockedAgent.runAgent.mockRejectedValue(new Error('Tavily search failed'))

    renderAt('/research')
    await screen.findByText(/Tavily Ready/i)

    await user.click(screen.getByRole('button', { name: /Run Research/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/enter a research objective/i)

    await user.type(screen.getByLabelText(/Research objective/i), 'Research RAG')
    await user.click(screen.getByRole('button', { name: /Run Research/i }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
  })

  it('renders structured research report and persisted report link inside AI Assistant', async () => {
    const user = userEvent.setup()
    mockedConv.createConversation.mockResolvedValue({
      id: 'conv-r1',
      title: 'New Conversation',
      status: 'active',
      created_at: '2026-12-16T10:00:00Z',
      updated_at: '2026-12-16T10:00:00Z',
      last_message_at: null,
      archived_at: null,
      message_count: 0,
      has_pending_approval: false,
    })
    mockedConv.getConversation.mockResolvedValue({
      conversation: {
        id: 'conv-r1',
        title: 'Research LangGraph persistence',
        status: 'active',
        created_at: '2026-12-16T10:00:00Z',
        updated_at: '2026-12-16T10:00:00Z',
        last_message_at: '2026-12-16T10:00:05Z',
        archived_at: null,
        message_count: 2,
        has_pending_approval: false,
      },
      messages: [
        {
          id: 'm1',
          conversation_id: 'conv-r1',
          role: 'user',
          content: 'Research LangGraph persistence',
          sequence_number: 1,
          agent_run_id: 'run-a1',
          display_metadata: null,
          created_at: '2026-12-16T10:00:00Z',
        },
        {
          id: 'm2',
          conversation_id: 'conv-r1',
          role: 'assistant',
          content: 'Report summary',
          sequence_number: 2,
          agent_run_id: 'run-a1',
          display_metadata: {
            detected_intent: 'research',
            research_report_id: 'rep-111',
            research_status: 'completed',
          },
          created_at: '2026-12-16T10:00:05Z',
        },
      ],
      pending_approval: null,
    })
    mockedAgent.runAgent.mockResolvedValue({
      run_id: 'run-a1',
      conversation_id: 'conv-r1',
      final_response: 'Report summary',
      detected_intent: 'research',
      intent_confidence: 0.95,
      execution_status: 'completed',
      actual_provider: 'gemini',
      actual_model: 'gemini/gemini-3.5-flash-lite',
      fallback_used: false,
      tool_executions: [],
      token_usage: { input_tokens: 20, output_tokens: 15, total_tokens: 35 },
      duration_ms: 2100,
      research_report_id: 'rep-111',
      research_status: 'completed',
      research_report: { ...DETAIL_REPORT.report_content, status: 'completed' },
      research_sources: [
        {
          source_id: 'SRC-1',
          title: 'LangGraph Official Persistence Docs',
          url: 'https://langchain-ai.github.io/langgraph/concepts/persistence/',
          canonical_url: 'https://langchain-ai.github.io/langgraph/concepts/persistence/',
          domain: 'langchain-ai.github.io',
          content_excerpt: 'Thread-level persistence.',
          provider_relevance_score: 0.9,
          published_at: null,
          retrieved_at: '2026-12-16T10:00:00Z',
          search_query: 'langgraph persistence',
        },
      ],
      research_source_count: 1,
      research_citation_count: 1,
      research_search_attempt_count: 1,
      research_iteration_count: 1,
      research_duration_ms: 2100,
      estimated_search_credits: 1.0,
      research_stages_completed: ['Planning research'],
    })

    renderAt('/assistant')
    await screen.findByText(/Ask the Assistant/i)
    await user.type(screen.getByLabelText(/Assistant message/i), 'Research LangGraph persistence')
    await user.click(screen.getByRole('button', { name: /Send Prompt/i }))

    expect(await screen.findByText(/Research Complete/i)).toBeInTheDocument()
    const link = await screen.findByRole('link', { name: /Open Saved Report/i })
    expect(link).toHaveAttribute('href', '/research?report=rep-111')
  })
})
