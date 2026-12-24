import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import axios, { AxiosError, AxiosHeaders } from 'axios'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { extractApiErrorMessage } from '../utils/errors'
import { App } from '../app/App'
import { agentService } from '../services/agents/agentService'
import { approvalService } from '../services/approvals/approvalService'
import { authService } from '../services/auth/authService'
import { conversationService } from '../services/conversations/conversationService'
import { operationsService } from '../services/operations/operationsService'
import { clearAccessToken, setAccessToken } from '../services/auth/tokenStore'
import type { AgentCapabilitiesResponse, AgentRunResponse } from '../types/agent'
import type { ApprovalRequestRead } from '../types/approval'
import type { User } from '../types/auth'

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

vi.mock('../services/operations/operationsService', () => ({
  operationsService: {
    listCustomers: vi.fn(),
    listOrders: vi.fn(),
    listInvoices: vi.fn(),
    listTickets: vi.fn(),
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

vi.mock('../services/approvals/approvalService', () => ({
  approvalService: {
    listApprovals: vi.fn(),
    getApprovalDetail: vi.fn(),
    approveRequest: vi.fn(),
    rejectRequest: vi.fn(),
    cancelRequest: vi.fn(),
    recoverRequest: vi.fn(),
  },
}))

const mockedAuth = vi.mocked(authService)
const mockedAgent = vi.mocked(agentService)
const mockedOps = vi.mocked(operationsService)
const mockedConv = vi.mocked(conversationService)
const mockedApproval = vi.mocked(approvalService)

const TEST_USER: User = {
  id: '11111111-1111-1111-1111-111111111111',
  email: 'alex@company.com',
  full_name: 'Alex Morgan',
  role: 'employee',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const CAPABILITIES: AgentCapabilitiesResponse = {
  workflow_name: 'copilot_foundation',
  active_phase: 'Phase 5',
  primary_model: 'gemini/gemini-2.5-flash',
  primary_provider: 'gemini',
  primary_configured: true,
  fallback_enabled: true,
  fallback_model: 'groq/openai/gpt-oss-20b',
  fallback_provider: 'groq',
  fallback_configured: true,
  supported_intents: ['general', 'knowledge', 'operations'],
  unavailable_future_intents: ['research'],
  available_tools: [
    {
      name: 'calculate',
      description: 'Perform basic arithmetic on two finite numbers.',
      read_only: true,
      timeout_seconds: 3,
      tool_category: 'general',
    },
    {
      name: 'get_order',
      description: 'Look up authorized order details.',
      read_only: true,
      timeout_seconds: 5,
      tool_category: 'operations',
    },
  ],
  limits: {
    max_steps: 10,
    max_tool_calls: 4,
    max_execution_seconds: 60,
    max_input_chars: 4000,
    knowledge_retrieval_top_k: 5,
    knowledge_max_context_chars: 16000,
  },
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  )
}

describe('Phase 3 AI Assistant UI', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearAccessToken()
    mockedAuth.restoreSession.mockResolvedValue(null)
    mockedAuth.getHealth.mockResolvedValue({
      status: 'healthy',
      environment: 'development',
      dependencies: { database: 'ok', redis: 'ok' },
    })
    mockedAgent.getCapabilities.mockResolvedValue(CAPABILITIES)
    mockedAgent.listRuns.mockResolvedValue({ items: [], total: 0 })
    mockedConv.listConversations.mockResolvedValue({ items: [], total: 0, limit: 30, offset: 0 })
    mockedConv.createConversation.mockResolvedValue({
      id: 'conv-1',
      title: 'New Conversation',
      status: 'active',
      created_at: '2026-12-12T00:00:00Z',
      updated_at: '2026-12-12T00:00:00Z',
      last_message_at: null,
      archived_at: null,
      message_count: 0,
      has_pending_approval: false,
    })
    mockedConv.getConversation.mockResolvedValue({
      conversation: {
        id: 'conv-1',
        title: 'New Conversation',
        status: 'active',
        created_at: '2026-12-12T00:00:00Z',
        updated_at: '2026-12-12T00:00:00Z',
        last_message_at: null,
        archived_at: null,
        message_count: 0,
        has_pending_approval: false,
      },
      messages: [],
      pending_approval: null,
    })
    mockedApproval.listApprovals.mockResolvedValue({ items: [], total: 0, limit: 40, offset: 0 })
  })

  it('redirects unauthenticated users away from /assistant', async () => {
    renderAt('/assistant')
    expect(await screen.findByRole('heading', { name: /sign in to ops copilot/i })).toBeInTheDocument()
  })

  it('enables AI Assistant link and executes prompt with tool telemetry', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockImplementationOnce(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: TEST_USER,
      }
    })

    let resolveRun: ((value: AgentRunResponse) => void) | undefined
    mockedAgent.runAgent.mockImplementationOnce(
      () =>
        new Promise<AgentRunResponse>((resolve) => {
          resolveRun = resolve
        }),
    )

    renderAt('/assistant')

    expect(await screen.findByRole('heading', { name: 'AI Assistant' })).toBeInTheDocument()
    const navLink = screen.getByRole('link', { name: /ai assistant/i })
    expect(navLink).toHaveAttribute('href', '/assistant')
    expect(await screen.findByText('gemini/gemini-2.5-flash')).toBeInTheDocument()

    const textarea = screen.getByPlaceholderText(/ask a question or request a calculation/i)
    await user.type(textarea, 'What is 6 * 7?')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))

    expect(await screen.findByRole('button', { name: /running workflow/i })).toBeDisabled()

    resolveRun?.({
      run_id: 'run-123',
      final_response: '6 multiplied by 7 equals 42.',
      detected_intent: 'general',
      intent_confidence: 0.97,
      execution_status: 'completed',
      actual_provider: 'gemini',
      actual_model: 'gemini/gemini-2.5-flash',
      fallback_used: false,
      tool_executions: [
        {
          tool_name: 'calculate',
          status: 'completed',
          duration_ms: 4,
          safe_error_category: null,
        },
      ],
      token_usage: { input_tokens: 20, output_tokens: 22, total_tokens: 42 },
      duration_ms: 145,
    })

    expect(await screen.findByText('6 multiplied by 7 equals 42.')).toBeInTheDocument()
    expect(screen.getByText(/tool executions \(1\)/i)).toBeInTheDocument()
    expect(screen.getByText(/#1 calculate/i)).toBeInTheDocument()
    expect(screen.getByText(/42 tokens/i)).toBeInTheDocument()
  })

  it('displays safe API error alert when assistant execution fails', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockImplementationOnce(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: TEST_USER,
      }
    })
    mockedAgent.runAgent.mockRejectedValueOnce(new Error('LLM provider is temporarily unavailable'))

    renderAt('/assistant')
    const textarea = await screen.findByPlaceholderText(/ask a question or request a calculation/i)
    await user.type(textarea, 'Hello assistant')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))

    const alerts = await screen.findAllByRole('alert')
    expect(alerts.some((el) => /temporarily unavailable/i.test(el.textContent ?? ''))).toBe(true)
  })

  it('renders Phase 4 grounded knowledge answers, citations, safe excerpts, and insufficient evidence state', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockImplementationOnce(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: TEST_USER,
      }
    })

    mockedAgent.runAgent
      .mockResolvedValueOnce({
        run_id: 'run-rag-1',
        final_response: 'Employees receive 18 annual leave days [EV-1].',
        detected_intent: 'knowledge',
        intent_confidence: 0.98,
        execution_status: 'completed',
        actual_provider: 'gemini',
        actual_model: 'gemini/gemini-3.5-flash-lite',
        fallback_used: false,
        tool_executions: [],
        token_usage: { input_tokens: 150, output_tokens: 30, total_tokens: 180 },
        duration_ms: 420,
        answer_status: 'answered',
        retrieval_mode: 'hybrid',
        retrieved_chunk_count: 1,
        retrieval_duration_ms: 85,
        generation_duration_ms: 310,
        citations: [
          {
            evidence_id: 'EV-1',
            document_id: 'doc-1',
            document_name: 'leave_policy.pdf',
            chunk_id: 'chunk-1',
            chunk_index: 0,
            page_number: 2,
            excerpt: 'Employees receive 18 annual leave days. <script>alert(1)</script>',
            retrieval_source: 'hybrid',
          },
        ],
      })
      .mockResolvedValueOnce({
        run_id: 'run-rag-2',
        final_response:
          'I could not find sufficient information in your available documents to answer this question reliably.',
        detected_intent: 'knowledge',
        intent_confidence: 0.91,
        execution_status: 'completed',
        actual_provider: 'gemini',
        actual_model: 'gemini/gemini-3.5-flash-lite',
        fallback_used: false,
        tool_executions: [],
        token_usage: { input_tokens: 80, output_tokens: 20, total_tokens: 100 },
        duration_ms: 290,
        answer_status: 'insufficient_evidence',
        retrieval_mode: 'hybrid',
        retrieved_chunk_count: 1,
        retrieval_duration_ms: 50,
        generation_duration_ms: 210,
        citations: [],
      })

    renderAt('/assistant')
    const textarea = await screen.findByPlaceholderText(/ask a question or request a calculation/i)

    // 1. Grounded answer with citation & safe HTML/script escaping
    await user.type(textarea, 'How many annual leave days do employees receive?')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))

    expect(await screen.findByText(/grounded answer/i)).toBeInTheDocument()
    expect(screen.getByText(/source references \(1\)/i)).toBeInTheDocument()
    expect(screen.getByText('leave_policy.pdf')).toBeInTheDocument()
    expect(screen.getByText('Page 2')).toBeInTheDocument()
    expect(screen.getByText(/<script>alert\(1\)<\/script>/i)).toBeInTheDocument()
    expect(document.querySelector('script')).toBeNull()

    // 2. Insufficient-evidence state
    await user.type(textarea, 'What is annual company revenue?')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))

    expect(
      await screen.findByText(/insufficient verified evidence in your available knowledge base/i),
    ).toBeInTheDocument()
  })

  it('renders Phase 5 Operations lookup, tool sequence, references, not-found, and read-only warning', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockImplementationOnce(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: TEST_USER,
      }
    })

    mockedAgent.runAgent
      .mockResolvedValueOnce({
        run_id: 'run-ops-1',
        final_response: 'Order ORD-1001 is delivered and eligible for refund up to $250.00 USD.',
        detected_intent: 'operations',
        intent_confidence: 0.99,
        execution_status: 'completed',
        actual_provider: 'gemini',
        actual_model: 'gemini/gemini-3.5-flash-lite',
        fallback_used: false,
        tool_executions: [
          { tool_name: 'get_order', status: 'completed', duration_ms: 12, safe_error_category: null },
          { tool_name: 'get_payment_status', status: 'completed', duration_ms: 9, safe_error_category: null },
          { tool_name: 'check_refund_eligibility', status: 'completed', duration_ms: 8, safe_error_category: null },
        ],
        token_usage: { input_tokens: 120, output_tokens: 40, total_tokens: 160 },
        duration_ms: 610,
        operations_status: 'completed',
        business_references: [
          { reference_id: 'ORD-1001', record_type: 'order', status: 'delivered', summary: '250.00 USD' },
          { reference_id: 'PAY-1001', record_type: 'payment', status: 'completed', summary: '250.00 USD (card)' },
        ],
      })
      .mockResolvedValueOnce({
        run_id: 'run-ops-2',
        final_response: 'Order ORD-999999 was not found within your scope.',
        detected_intent: 'operations',
        intent_confidence: 0.94,
        execution_status: 'completed',
        actual_provider: 'gemini',
        actual_model: 'gemini/gemini-3.5-flash-lite',
        fallback_used: false,
        tool_executions: [
          { tool_name: 'get_order', status: 'completed', duration_ms: 7, safe_error_category: null },
        ],
        token_usage: { input_tokens: 70, output_tokens: 20, total_tokens: 90 },
        duration_ms: 300,
        operations_status: 'not_found',
        business_references: [],
      })
      .mockResolvedValueOnce({
        run_id: 'run-ops-3',
        final_response: 'Write actions are disabled in Phase 5. No refund was created.',
        detected_intent: 'operations',
        intent_confidence: 0.97,
        execution_status: 'completed',
        actual_provider: 'gemini',
        actual_model: 'gemini/gemini-3.5-flash-lite',
        fallback_used: false,
        tool_executions: [
          { tool_name: 'check_refund_eligibility', status: 'completed', duration_ms: 10, safe_error_category: null },
        ],
        token_usage: { input_tokens: 90, output_tokens: 30, total_tokens: 120 },
        duration_ms: 350,
        operations_status: 'read_only_refusal',
        business_references: [
          { reference_id: 'ORD-1001', record_type: 'order', status: null, summary: 'refund_eligible=True' },
        ],
      })

    renderAt('/assistant')
    expect(await screen.findByText(/operations & hitl active/i)).toBeInTheDocument()
    const textarea = screen.getByPlaceholderText(/ask a question or request a calculation/i)

    // 1. Multi-tool success
    await user.type(textarea, 'Check ORD-1001 payment and refund eligibility')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))
    expect(await screen.findByText(/verified business references \(2\)/i)).toBeInTheDocument()
    expect(screen.getByText(/#1 get_order/i)).toBeInTheDocument()
    expect(screen.getByText(/#3 check_refund_eligibility/i)).toBeInTheDocument()

    // 2. Not found
    await user.type(textarea, 'Check ORD-999999')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))
    expect(await screen.findByText(/no matching authorized business record was found/i)).toBeInTheDocument()

    // 3. Read-only mutation refusal banner
    await user.type(textarea, 'Execute a refund for ORD-1001')
    await user.click(screen.getByRole('button', { name: /send prompt/i }))
    expect(await screen.findByText(/no business record was created or modified/i)).toBeInTheDocument()
  })

  it('renders lightweight read-only Business Operations Explorer at /operations', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockImplementationOnce(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: TEST_USER,
      }
    })
    mockedOps.listOrders.mockResolvedValueOnce({
      items: [
        {
          order_reference: 'ORD-1001',
          customer_reference: 'CUST-1001',
          status: 'delivered',
          order_date: '2026-12-01T00:00:00Z',
          delivery_date: '2026-12-05T00:00:00Z',
          total_amount: '250.00',
          currency: 'USD',
          item_count: 2,
        },
      ],
      total: 1,
    })
    mockedOps.listCustomers.mockResolvedValueOnce({
      items: [
        {
          customer_reference: 'CUST-1001',
          name: 'Aria Patel',
          company_name: 'Northstar Supply Co.',
          masked_email: 'a***l@northstar-demo.example',
          status: 'active',
          created_at: '2026-12-01T00:00:00Z',
        },
      ],
      total: 1,
    })

    renderAt('/operations')
    expect(await screen.findByRole('heading', { name: /business operations explorer/i })).toBeInTheDocument()
    expect(await screen.findByText('ORD-1001')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /^customers$/i }))
    expect(await screen.findByText('Aria Patel')).toBeInTheDocument()
    expect(screen.getByText('a***l@northstar-demo.example')).toBeInTheDocument()
  })

  it('renders Phase 6 persistent conversation list, pending approval banner, and Approvals page workflow', async () => {
    const user = userEvent.setup()
    const ADMIN_USER: User = { ...TEST_USER, id: 'admin-999', role: 'admin', email: 'admin@company.com' }
    mockedAuth.restoreSession.mockImplementation(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: ADMIN_USER,
      }
    })

    const pendingItem: ApprovalRequestRead = {
      id: 'app-1',
      owner_user_id: TEST_USER.id,
      requester_email: TEST_USER.email,
      conversation_id: 'conv-1',
      agent_run_id: 'run-1',
      action_type: 'request_refund',
      action_payload: { order_reference: 'ORD-1001', amount: '25.00', currency: 'USD', reason: 'Damaged' },
      action_summary: 'Create pending synthetic refund of 25.00 USD for order ORD-1001',
      risk_level: 'high',
      status: 'pending',
      decision_reason: null,
      decided_by_user_id: null,
      decided_by_email: null,
      decided_at: null,
      executed_at: null,
      execution_result_summary: null,
      safe_error_message: null,
      expires_at: '2026-12-13T00:00:00Z',
      created_at: '2026-12-12T00:00:00Z',
      updated_at: '2026-12-12T00:00:00Z',
    }
    mockedApproval.listApprovals.mockResolvedValue({
      items: [pendingItem],
      total: 1,
      limit: 40,
      offset: 0,
    })
    mockedApproval.approveRequest.mockResolvedValueOnce({
      approval: {
        ...pendingItem,
        status: 'executed',
        execution_result_summary: { record_type: 'refund', reference_id: 'REF-1003', status: 'pending' },
      },
      resumed_response: 'Approved action executed: Created pending synthetic refund REF-1003.',
      agent_run_id: 'run-1',
      conversation_id: 'conv-1',
      execution_outcome: 'approved_executed',
    })

    renderAt('/approvals')
    expect(await screen.findByRole('heading', { name: /human approvals/i })).toBeInTheDocument()
    expect(await screen.findByText(/create pending synthetic refund of 25\.00 usd/i)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /^approve$/i }))
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    await user.type(screen.getByLabelText(/decision reason/i), 'Verified claim')
    await user.click(screen.getByRole('button', { name: /confirm & execute/i }))

    expect(mockedApproval.approveRequest).toHaveBeenCalledWith('app-1', 'Verified claim')
  })

  it('renders Phase 6 persistent conversation sidebar, rename, and pending approval card in /assistant', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockImplementation(async () => {
      setAccessToken('valid-token')
      return {
        access_token: 'valid-token',
        token_type: 'bearer',
        expires_in: 900,
        user: TEST_USER,
      }
    })

    const savedConv = {
      id: 'conv-saved',
      title: 'Saved Operations Thread',
      status: 'active' as const,
      created_at: '2026-12-12T00:00:00Z',
      updated_at: '2026-12-12T00:00:00Z',
      last_message_at: '2026-12-12T00:05:00Z',
      archived_at: null,
      message_count: 2,
      has_pending_approval: true,
    }
    mockedConv.listConversations.mockResolvedValue({
      items: [savedConv],
      total: 1,
      limit: 30,
      offset: 0,
    })
    mockedConv.renameConversation.mockResolvedValueOnce({
      ...savedConv,
      title: 'Renamed Thread',
    })
    mockedConv.getConversation.mockResolvedValue({
      conversation: savedConv,
      messages: [
        {
          id: 'm1',
          conversation_id: 'conv-saved',
          role: 'user',
          content: 'Create support ticket for CUST-1001',
          sequence_number: 1,
          agent_run_id: 'run-p1',
          display_metadata: null,
          created_at: '2026-12-12T00:01:00Z',
        },
        {
          id: 'm2',
          conversation_id: 'conv-saved',
          role: 'assistant',
          content: 'Approval request queued for administrator review.',
          sequence_number: 2,
          agent_run_id: 'run-p1',
          display_metadata: { detected_intent: 'operations', operations_status: 'pending_approval' },
          created_at: '2026-12-12T00:01:05Z',
        },
      ],
      pending_approval: {
        id: 'app-99',
        conversation_id: 'conv-saved',
        agent_run_id: 'run-p1',
        action_type: 'create_support_ticket',
        action_summary: 'Create high-priority ticket for CUST-1001',
        risk_level: 'medium',
        status: 'pending',
        action_payload: { customer_reference: 'CUST-1001' },
        expires_at: '2026-12-13T00:00:00Z',
        created_at: '2026-12-12T00:01:05Z',
      },
    })

    renderAt('/assistant?c=conv-saved')
    expect(await screen.findByText('Saved Operations Thread')).toBeInTheDocument()
    expect(await screen.findByText(/pending human approval/i)).toBeInTheDocument()
    expect(screen.getByText(/create high-priority ticket for cust-1001/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /send prompt/i })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: /rename saved operations thread/i }))
    const input = screen.getByLabelText(/conversation title/i)
    await user.clear(input)
    await user.type(input, 'Renamed Thread')
    await user.click(screen.getByRole('button', { name: /save title/i }))
    expect(mockedConv.renameConversation).toHaveBeenCalledWith('conv-saved', 'Renamed Thread')
  })

  it('distinguishes network timeout from upstream provider unavailability errors', () => {
    const timeoutErr = new AxiosError(
      'timeout of 65000ms exceeded',
      'ECONNABORTED',
      undefined,
      undefined,
      undefined,
    )
    expect(axios.isAxiosError(timeoutErr)).toBe(true)
    expect(extractApiErrorMessage(timeoutErr)).toMatch(/timed out waiting for a server response/i)

    const unavailableErr = new AxiosError(
      'Request failed with status code 502',
      'ERR_BAD_RESPONSE',
      undefined,
      undefined,
      {
        status: 502,
        statusText: 'Bad Gateway',
        headers: {},
        config: { headers: new AxiosHeaders() },
        data: {},
      },
    )
    expect(extractApiErrorMessage(unavailableErr)).toMatch(/providers are temporarily unavailable/i)
  })

  it('loads Assistant workspace metadata once without searchParams loop and survives partial failure', async () => {
    setAccessToken('jwt-token')
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'jwt-token',
      token_type: 'bearer',
      expires_in: 900,
      user: TEST_USER,
    })
    mockedAgent.getCapabilities.mockResolvedValueOnce(CAPABILITIES)
    mockedAgent.listRuns.mockRejectedValueOnce(new Error('Recent runs endpoint timed out'))
    mockedConv.listConversations.mockResolvedValueOnce({
      items: [
        {
          id: 'conv-auto-1',
          title: 'First Thread',
          status: 'active',
          message_count: 0,
          has_pending_approval: false,
          created_at: '2026-12-12T00:00:00Z',
          updated_at: '2026-12-12T00:00:00Z',
          last_message_at: null,
          archived_at: null,
        },
      ],
      total: 1,
      limit: 30,
      offset: 0,
    })
    mockedConv.getConversation.mockResolvedValueOnce({
      conversation: {
        id: 'conv-auto-1',
        title: 'First Thread',
        status: 'active',
        message_count: 0,
        has_pending_approval: false,
        created_at: '2026-12-12T00:00:00Z',
        updated_at: '2026-12-12T00:00:00Z',
        last_message_at: null,
        archived_at: null,
      },
      messages: [],
      pending_approval: null,
    })

    renderAt('/assistant')
    expect(await screen.findByText('First Thread')).toBeInTheDocument()
    // Capabilities must still populate even though listRuns rejected
    expect(screen.getByText('gemini/gemini-2.5-flash')).toBeInTheDocument()
    // Setting ?c=conv-auto-1 must NOT re-trigger workspace metadata fetches
    expect(mockedAgent.getCapabilities).toHaveBeenCalledTimes(1)
    expect(mockedAgent.listRuns).toHaveBeenCalledTimes(1)
    expect(mockedConv.listConversations).toHaveBeenCalledTimes(1)
  })
})
