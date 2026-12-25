import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { authService } from '../services/auth/authService'
import { clearAccessToken, getAccessToken, setAccessToken } from '../services/auth/tokenStore'
import type { User } from '../types/auth'

vi.mock('../services/auth/authService', () => ({
  authService: {
    getAuthConfig: vi.fn(),
    register: vi.fn(),
    login: vi.fn(),
    restoreSession: vi.fn(),
    logout: vi.fn(),
    getMe: vi.fn(),
    listUsers: vi.fn(),
    getHealth: vi.fn(),
  },
}))

const mockedAuth = vi.mocked(authService)

const EMPLOYEE_USER: User = {
  id: '11111111-1111-1111-1111-111111111111',
  email: 'alex@company.com',
  full_name: 'Alex Morgan',
  role: 'employee',
  is_active: true,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

function renderAt(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <App />
    </MemoryRouter>,
  )
}

describe('Frontend Authentication & Protected Routes', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearAccessToken()
    mockedAuth.getAuthConfig.mockResolvedValue({ public_registration_enabled: true })
    mockedAuth.restoreSession.mockResolvedValue(null)
    mockedAuth.getHealth.mockResolvedValue({
      status: 'healthy',
      environment: 'development',
      dependencies: { database: 'ok', redis: 'ok' },
    })
  })

  it('redirects unauthenticated user from /dashboard to /login', async () => {
    renderAt('/dashboard')

    expect(await screen.findByRole('heading', { name: /sign in to ops copilot/i })).toBeInTheDocument()
  })

  it('validates login form and displays backend errors safely', async () => {
    const user = userEvent.setup()
    mockedAuth.login.mockRejectedValueOnce(new Error('Invalid email or password'))

    renderAt('/login')
    const submitBtn = await screen.findByRole('button', { name: /sign in/i })

    // Empty submit triggers client-side validation without calling API.
    await user.click(submitBtn)
    expect(await screen.findByText(/email is required/i)).toBeInTheDocument()
    expect(screen.getByText(/password is required/i)).toBeInTheDocument()
    expect(mockedAuth.login).not.toHaveBeenCalled()

    // Invalid credentials show alert error.
    await user.type(screen.getByLabelText(/work email/i), 'alex@company.com')
    await user.type(screen.getByLabelText(/password/i), 'WrongPass1')
    await user.click(submitBtn)

    expect(await screen.findByRole('alert')).toHaveTextContent(/invalid email or password/i)
  })

  it('logs in, stores token in memory only, renders dashboard, and logs out cleanly', async () => {
    const user = userEvent.setup()
    mockedAuth.login.mockImplementationOnce(async () => {
      setAccessToken('in-memory-jwt-token')
      return {
        access_token: 'in-memory-jwt-token',
        token_type: 'bearer',
        expires_in: 900,
        user: EMPLOYEE_USER,
      }
    })
    mockedAuth.logout.mockImplementationOnce(async () => {
      clearAccessToken()
    })

    renderAt('/login')
    await user.type(await screen.findByLabelText(/work email/i), 'alex@company.com')
    await user.type(screen.getByLabelText(/password/i), 'Password123')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    expect(await screen.findByRole('heading', { name: /operations overview/i })).toBeInTheDocument()
    expect(screen.getAllByText('Alex Morgan').length).toBeGreaterThan(0)
    expect(getAccessToken()).toBe('in-memory-jwt-token')
    expect(window.localStorage.length).toBe(0)

    // Research Agent is active; admin-only Evaluation nav item is hidden from employee accounts.
    const researchLinks = screen.getAllByRole('link', { name: /Research Agent/i })
    expect(researchLinks.some((el) => el.getAttribute('href') === '/research')).toBe(true)
    expect(screen.queryByText('Evaluation')).not.toBeInTheDocument()

    // Logout clears state and returns to /login.
    await user.click(screen.getByRole('button', { name: /logout/i }))
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: /sign in to ops copilot/i })).toBeInTheDocument()
    })
    expect(getAccessToken()).toBeNull()
  })

  it('validates registration form and submits valid employee registration', async () => {
    const user = userEvent.setup()
    mockedAuth.register.mockResolvedValueOnce(EMPLOYEE_USER)

    renderAt('/register')
    const submitBtn = await screen.findByRole('button', { name: /create account/i })

    await user.type(screen.getByLabelText(/full name/i), 'A')
    await user.type(screen.getByLabelText(/work email/i), 'bad-email')
    await user.type(screen.getByLabelText(/^password$/i), 'short')
    await user.type(screen.getByLabelText(/confirm password/i), 'different')
    await user.click(submitBtn)

    expect(await screen.findByText(/full name must be at least 2 characters/i)).toBeInTheDocument()
    expect(screen.getByText(/enter a valid email address/i)).toBeInTheDocument()
    expect(screen.getByText(/password must be at least 8 characters/i)).toBeInTheDocument()
    expect(screen.getByText(/passwords do not match/i)).toBeInTheDocument()
    expect(mockedAuth.register).not.toHaveBeenCalled()

    await user.clear(screen.getByLabelText(/full name/i))
    await user.type(screen.getByLabelText(/full name/i), 'Alex Morgan')
    await user.clear(screen.getByLabelText(/work email/i))
    await user.type(screen.getByLabelText(/work email/i), 'alex@company.com')
    await user.clear(screen.getByLabelText(/^password$/i))
    await user.type(screen.getByLabelText(/^password$/i), 'Password123')
    await user.clear(screen.getByLabelText(/confirm password/i))
    await user.type(screen.getByLabelText(/confirm password/i), 'Password123')
    await user.click(submitBtn)

    await waitFor(() => {
      expect(mockedAuth.register).toHaveBeenCalledWith({
        full_name: 'Alex Morgan',
        email: 'alex@company.com',
        password: 'Password123',
      })
    })
    expect(await screen.findByRole('heading', { name: /sign in to ops copilot/i })).toBeInTheDocument()
  })

  it('restores authenticated session via refresh on initial mount', async () => {
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'restored-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: EMPLOYEE_USER,
    })

    renderAt('/profile')
    expect(await screen.findByRole('heading', { name: /account & settings/i })).toBeInTheDocument()
    expect(screen.getAllByText('alex@company.com').length).toBeGreaterThan(0)
  })

  it('shows loading state during initial session check and admin directory for admin users', async () => {
    const deferred: {
      resolve?: (value: Awaited<ReturnType<typeof authService.restoreSession>>) => void
    } = {}
    mockedAuth.restoreSession.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          deferred.resolve = resolve
        }),
    )
    mockedAuth.listUsers.mockResolvedValueOnce({
      items: [
        {
          ...EMPLOYEE_USER,
          role: 'admin',
          email: 'admin@company.com',
          full_name: 'Admin Lead',
        },
      ],
      total: 1,
    })

    renderAt('/dashboard')
    expect(screen.getByText(/verifying your session/i)).toBeInTheDocument()

    deferred.resolve?.({
      access_token: 'admin-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: {
        ...EMPLOYEE_USER,
        role: 'admin',
        email: 'admin@company.com',
        full_name: 'Admin Lead',
      },
    })

    expect(await screen.findByText(/workspace directory \(admin only\)/i)).toBeInTheDocument()
    expect((await screen.findAllByText('admin@company.com')).length).toBeGreaterThan(0)
  })

  it('hides self-registration links and disables /register when public registration is disabled', async () => {
    mockedAuth.getAuthConfig.mockResolvedValue({ public_registration_enabled: false })

    renderAt('/login')
    await screen.findByRole('heading', { name: /sign in to ops copilot/i })
    expect(
      await screen.findByText(/self-service registration is disabled/i),
    ).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /create an account/i })).not.toBeInTheDocument()

    renderAt('/register')
    expect(
      await screen.findByRole('heading', { name: /public registration disabled/i }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /create account/i })).not.toBeInTheDocument()
  })
})
