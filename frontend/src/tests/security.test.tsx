import { AxiosError, AxiosHeaders } from 'axios'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { authService } from '../services/auth/authService'
import { setAccessToken } from '../services/auth/tokenStore'
import { securityService } from '../services/security/securityService'
import { agentService } from '../services/agents/agentService'
import { conversationService } from '../services/conversations/conversationService'
import { approvalService } from '../services/approvals/approvalService'
import type { User } from '../types/auth'
import { extractApiErrorInfo } from '../utils/errors'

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

vi.mock('../services/security/securityService', () => ({
  securityService: {
    getReadiness: vi.fn(),
    getSecuritySummary: vi.fn(),
    listSecurityEvents: vi.fn(),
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
const mockedSec = vi.mocked(securityService)
const mockedAgent = vi.mocked(agentService)
const mockedConv = vi.mocked(conversationService)
const mockedApprovals = vi.mocked(approvalService)

const EMPLOYEE_USER: User = {
  id: 'emp-1',
  email: 'emp@company.com',
  full_name: 'Emp One',
  role: 'employee',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const ADMIN_USER: User = {
  id: 'admin-1',
  email: 'admin@company.com',
  full_name: 'Admin One',
  role: 'admin',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

function makeAxiosError(
  status: number,
  data: { detail?: string; code?: string },
  headers: Record<string, string> = {},
): AxiosError {
  const err = new AxiosError('Request failed')
  err.response = {
    status,
    statusText: 'Error',
    headers: new AxiosHeaders(headers),
    config: { headers: new AxiosHeaders() },
    data,
  }
  return err
}

describe('Phase 8 Security Error Handling & Role Views', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setAccessToken('test-token')
    mockedAuth.getHealth.mockResolvedValue({
      status: 'healthy',
      environment: 'development',
      dependencies: { database: 'ok', redis: 'ok' },
    })
    mockedSec.getReadiness.mockResolvedValue({
      status: 'ready',
      litellm_loaded: true,
      primary_configured: true,
      fallback_configured: true,
      research_configured: true,
      last_error_category: null,
      updated_at: '2026-12-17T00:00:00Z',
    })
    mockedConv.listConversations.mockResolvedValue({ items: [], total: 0, limit: 30, offset: 0 })
    mockedAgent.listRuns.mockResolvedValue({ items: [], total: 0 })
    mockedAgent.getCapabilities.mockResolvedValue({
      workflow_name: 'copilot_foundation',
      active_phase: 'Phase 8',
      primary_model: 'gemini/gemini-3.5-flash-lite',
      primary_provider: 'gemini',
      primary_configured: true,
      fallback_enabled: true,
      fallback_model: 'groq/openai/gpt-oss-20b',
      fallback_provider: 'groq',
      fallback_configured: true,
      research_configured: true,
      ai_runtime_status: 'ready',
      supported_intents: ['general', 'knowledge', 'operations', 'research'],
      unavailable_future_intents: [],
      available_tools: [],
      limits: { max_input_chars: 4000 },
    })
    mockedApprovals.listApprovals.mockResolvedValue({ items: [], total: 0, limit: 50, offset: 0 })
  })

  it('extracts structured metadata for 429, 503 initializing, guardrails, and pending reconciliation', () => {
    const rl = extractApiErrorInfo(
      makeAxiosError(429, { detail: 'Too many requests', code: 'rate_limit_exceeded' }, { 'retry-after': '42' }),
    )
    expect(rl.category).toBe('rate_limit')
    expect(rl.retryAfterSeconds).toBe(42)
    expect(rl.canSafeRetry).toBe(true)

    const initErr = extractApiErrorInfo(
      makeAxiosError(503, { detail: 'Initializing runtime', code: 'ai_runtime_initializing' }),
    )
    expect(initErr.category).toBe('ai_initializing')
    expect(initErr.canSafeRetry).toBe(true)

    const guardrail = extractApiErrorInfo(
      makeAxiosError(400, { detail: 'Blocked by guardrail', code: 'direct_prompt_injection_detected' }),
    )
    expect(guardrail.category).toBe('guardrail')
    expect(guardrail.canSafeRetry).toBe(false)

    const rec = extractApiErrorInfo(
      makeAxiosError(409, { code: 'pending_reconciliation' }),
    )
    expect(rec.category).toBe('reconciliation')
    expect(rec.canSafeRetry).toBe(false)
  })

  it('renders Security Overview exclusively for Admins and hides it from Employees', async () => {
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'tok-emp',
      token_type: 'bearer',
      expires_in: 900,
      user: EMPLOYEE_USER,
    })

    const { unmount } = render(
      <MemoryRouter initialEntries={['/dashboard']}>
        <App />
      </MemoryRouter>,
    )

    expect(await screen.findByText(/ai runtime readiness/i)).toBeInTheDocument()
    expect(screen.queryByText(/security overview \(admin only\)/i)).not.toBeInTheDocument()
    expect(mockedSec.getSecuritySummary).not.toHaveBeenCalled()
    unmount()

    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'tok-admin',
      token_type: 'bearer',
      expires_in: 900,
      user: ADMIN_USER,
    })
    mockedAuth.listUsers.mockResolvedValueOnce({ items: [ADMIN_USER, EMPLOYEE_USER], total: 2 })
    mockedSec.getSecuritySummary.mockResolvedValueOnce({
      total_events_24h: 3,
      blocked_requests_24h: 2,
      rate_limit_events_24h: 1,
      ai_runtime_status: 'ready',
      category_counts: { prompt_injection: 2, rate_limit_rejection: 1 },
      recent_events: [
        {
          event_id: 'sec-1',
          request_id: 'req-1',
          agent_run_id: null,
          user_id: null,
          event_category: 'prompt_injection',
          severity: 'high',
          policy_id: 'sec.input.prompt_injection',
          reason_code: 'direct_prompt_injection_detected',
          action_outcome: 'blocked',
          route_path: '/api/v1/agents/run',
          duration_ms: 4,
          created_at: '2026-12-17T10:00:00Z',
        },
      ],
    })

    render(
      <MemoryRouter initialEntries={['/dashboard']}>
        <App />
      </MemoryRouter>,
    )

    expect(await screen.findByText(/security overview \(admin only\)/i)).toBeInTheDocument()
    expect(await screen.findByText('direct_prompt_injection_detected')).toBeInTheDocument()
  })
})
