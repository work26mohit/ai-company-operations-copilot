import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { agentService } from '../services/agents/agentService'
import { authService } from '../services/auth/authService'
import { clearAccessToken, setAccessToken } from '../services/auth/tokenStore'
import type { AgentCapabilitiesResponse, AgentRunResponse } from '../types/agent'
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

const mockedAuth = vi.mocked(authService)
const mockedAgent = vi.mocked(agentService)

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
  active_phase: 'Phase 3',
  primary_model: 'gemini/gemini-2.5-flash',
  primary_provider: 'gemini',
  primary_configured: true,
  fallback_enabled: true,
  fallback_model: 'groq/openai/gpt-oss-20b',
  fallback_provider: 'groq',
  fallback_configured: true,
  supported_intents: ['general'],
  unavailable_future_intents: ['knowledge', 'operations', 'research'],
  available_tools: [
    {
      name: 'calculate',
      description: 'Perform basic arithmetic on two finite numbers.',
      read_only: true,
      timeout_seconds: 3,
    },
  ],
  limits: {
    max_steps: 10,
    max_tool_calls: 4,
    max_execution_seconds: 45,
    max_input_chars: 4000,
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
    expect(screen.getAllByText('calculate').length).toBeGreaterThanOrEqual(1)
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
})
