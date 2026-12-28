import { StrictMode } from 'react'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { AxiosAdapter, AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { apiClient, resolveApiBaseUrl } from '../services/api/apiClient'
import { adminUserService } from '../services/users/adminUserService'
import { clearAccessToken, getAccessToken } from '../services/auth/tokenStore'
import type { User } from '../types/auth'

const ADMIN_USER: User = {
  id: 'admin-1131',
  email: 'admin@company.com',
  full_name: 'Platform Admin',
  role: 'admin',
  is_active: true,
  must_change_password: false,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const EMPLOYEE_USER: User = {
  id: 'emp-1131',
  email: 'employee@company.com',
  full_name: 'Jordan Employee',
  role: 'employee',
  is_active: true,
  must_change_password: false,
  created_at: '2026-12-11T00:00:00Z',
  updated_at: '2026-12-11T00:00:00Z',
}

function makeAxiosResponse(
  config: InternalAxiosRequestConfig,
  status: number,
  data: unknown,
): AxiosResponse {
  return {
    data,
    status,
    statusText: String(status),
    headers: {},
    config,
  }
}

function makeAxiosError(
  config: InternalAxiosRequestConfig,
  status: number,
  data: unknown,
) {
  const err = new Error(`HTTP ${status}`) as Error & {
    isAxiosError: boolean
    config: InternalAxiosRequestConfig
    response: AxiosResponse
  }
  err.isAxiosError = true
  err.config = config
  err.response = makeAxiosResponse(config, status, data)
  return err
}

function renderAppWithStrictMode(initialPath: string) {
  return render(
    <StrictMode>
      <MemoryRouter initialEntries={[initialPath]}>
        <App />
      </MemoryRouter>
    </StrictMode>,
  )
}

describe('Phase 11.3.1 — Session Persistence, Single-Flight Refresh & 401 Handling', () => {
  const originalAdapter = apiClient.defaults.adapter

  beforeEach(() => {
    vi.clearAllMocks()
    clearAccessToken()
    window.localStorage.clear()
    window.sessionStorage.clear()
    document.cookie = 'copilot_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/'
  })

  afterEach(() => {
    cleanup()
    apiClient.defaults.adapter = originalAdapter
    clearAccessToken()
    document.cookie = 'copilot_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/'
  })

  it('normalizes mismatched loopback origins (localhost vs 127.0.0.1) while keeping same-origin and production URLs', () => {
    expect(resolveApiBaseUrl(undefined, '127.0.0.1')).toBe('/api/v1')
    expect(resolveApiBaseUrl('', '127.0.0.1')).toBe('/api/v1')
    expect(resolveApiBaseUrl('/api/v1', '127.0.0.1')).toBe('/api/v1')
    expect(resolveApiBaseUrl('http://localhost:8001/api/v1', '127.0.0.1')).toBe(
      'http://127.0.0.1:8001/api/v1',
    )
    expect(resolveApiBaseUrl('http://127.0.0.1:8001/api/v1', 'localhost')).toBe(
      'http://localhost:8001/api/v1',
    )
    expect(resolveApiBaseUrl('https://smartcopilot-ai.duckdns.org/api/v1', '127.0.0.1')).toBe(
      'https://smartcopilot-ai.duckdns.org/api/v1',
    )
  })

  it('restores admin session on simulated browser reload under StrictMode with one single-flight refresh', async () => {
    document.cookie = 'copilot_csrf_token=csrf-admin-token; path=/'
    const calls: string[] = []
    let csrfHeaderOnRefresh: unknown = null

    const adapter: AxiosAdapter = async (config) => {
      const url = `${config.method?.toUpperCase() ?? 'GET'} ${config.url ?? ''}`
      calls.push(url)
      if (config.url?.includes('/auth/refresh')) {
        csrfHeaderOnRefresh = config.headers?.['X-CSRF-Token']
        return makeAxiosResponse(config, 200, {
          access_token: 'fresh-admin-jwt',
          token_type: 'bearer',
          expires_in: 900,
          user: ADMIN_USER,
        })
      }
      if (config.url?.includes('/users/me')) {
        return makeAxiosResponse(config, 200, ADMIN_USER)
      }
      if (config.url?.includes('/admin/users')) {
        return makeAxiosResponse(config, 200, { items: [ADMIN_USER, EMPLOYEE_USER], total: 2 })
      }
      if (config.url?.includes('/health')) {
        return makeAxiosResponse(config, 200, {
          status: 'healthy',
          environment: 'development',
          dependencies: { database: 'ok', redis: 'ok' },
        })
      }
      return makeAxiosResponse(config, 200, {})
    }
    apiClient.defaults.adapter = adapter

    renderAppWithStrictMode('/users')

    expect(await screen.findByRole('heading', { name: /user management/i })).toBeInTheDocument()
    expect(await screen.findByText('Jordan Employee')).toBeInTheDocument()
    expect(csrfHeaderOnRefresh).toBe('csrf-admin-token')
    expect(calls.filter((c) => c.includes('/auth/refresh'))).toHaveLength(1)
    expect(getAccessToken()).toBe('fresh-admin-jwt')
    expect(window.localStorage.length).toBe(0)
    expect(window.sessionStorage.length).toBe(0)
  })

  it('restores employee session on reload and enforces must_change_password without losing session', async () => {
    document.cookie = 'copilot_csrf_token=csrf-emp-token; path=/'
    const adapter: AxiosAdapter = async (config) => {
      if (config.url?.includes('/auth/refresh')) {
        return makeAxiosResponse(config, 200, {
          access_token: 'fresh-emp-jwt',
          token_type: 'bearer',
          expires_in: 900,
          user: { ...EMPLOYEE_USER, must_change_password: true },
        })
      }
      return makeAxiosResponse(config, 200, {})
    }
    apiClient.defaults.adapter = adapter

    renderAppWithStrictMode('/dashboard')

    expect(
      await screen.findByRole('heading', { name: /password change required/i }),
    ).toBeInTheDocument()
    expect(getAccessToken()).toBe('fresh-emp-jwt')
  })

  it('redirects to login cleanly when refresh cookie/CSRF is missing or rejected', async () => {
    const calls: string[] = []
    const adapter: AxiosAdapter = async (config) => {
      calls.push(config.url ?? '')
      if (config.url?.includes('/auth/config')) {
        return makeAxiosResponse(config, 200, { public_registration_enabled: false })
      }
      return Promise.reject(
        makeAxiosError(config, 401, {
          detail: 'Refresh token invalid',
          code: 'authentication_failed',
        }),
      )
    }
    apiClient.defaults.adapter = adapter

    renderAppWithStrictMode('/dashboard')
    expect(
      await screen.findByRole('heading', { name: /sign in to ops copilot/i }),
    ).toBeInTheDocument()
    expect(calls.filter((c) => c.includes('/auth/refresh'))).toHaveLength(0)

    // Now test rejected refresh when CSRF cookie exists
    document.cookie = 'copilot_csrf_token=expired-csrf; path=/'
    renderAppWithStrictMode('/dashboard')
    await waitFor(() => {
      expect(calls.filter((c) => c.includes('/auth/refresh'))).toHaveLength(1)
    })
  })

  it('does NOT call /auth/refresh or log user out on invalid_current_password or invalid_admin_password 401', async () => {
    document.cookie = 'copilot_csrf_token=csrf-active; path=/'
    const user = userEvent.setup()
    let refreshCount = 0

    const adapter: AxiosAdapter = async (config) => {
      if (config.url?.includes('/auth/refresh')) {
        refreshCount += 1
        return makeAxiosResponse(config, 200, {
          access_token: 'active-admin-jwt',
          token_type: 'bearer',
          expires_in: 900,
          user: ADMIN_USER,
        })
      }
      if (config.url?.includes('/auth/change-password')) {
        return Promise.reject(
          makeAxiosError(config, 401, {
            detail: 'Current password is incorrect',
            code: 'invalid_current_password',
          }),
        )
      }
      if (config.url?.includes('/reset-password')) {
        return Promise.reject(
          makeAxiosError(config, 401, {
            detail: 'Administrator password verification failed',
            code: 'invalid_admin_password',
          }),
        )
      }
      return makeAxiosResponse(config, 200, { items: [], total: 0 })
    }
    apiClient.defaults.adapter = adapter

    renderAppWithStrictMode('/profile')
    expect(await screen.findByLabelText(/^current password$/i)).toBeInTheDocument()
    expect(refreshCount).toBe(1)

    await user.type(screen.getByLabelText(/^current password$/i), 'WrongPass1')
    await user.type(screen.getByLabelText(/^new password$/i), 'BetterPass2')
    await user.type(screen.getByLabelText(/^confirm new password$/i), 'BetterPass2')
    await user.click(screen.getByRole('button', { name: /update password/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(/current password is incorrect/i)
    // Must NOT have triggered an extra /auth/refresh call or cleared in-memory token
    expect(refreshCount).toBe(1)
    expect(getAccessToken()).toBe('active-admin-jwt')

    // Direct admin reset-password 401 with invalid_admin_password also skips refresh retry
    await expect(
      adminUserService.resetEmployeePassword('emp-1131', {
        admin_current_password: 'WrongAdmin1',
        new_temporary_password: 'TempPassword123',
        confirm_temporary_password: 'TempPassword123',
      }),
    ).rejects.toThrow()
    expect(refreshCount).toBe(1)
    expect(getAccessToken()).toBe('active-admin-jwt')
  })

  it('still refreshes once and retries when a non-credential 401 (expired JWT) occurs on protected requests', async () => {
    document.cookie = 'copilot_csrf_token=csrf-expired-jwt; path=/'
    let refreshCount = 0
    let getMeAttempts = 0

    const adapter: AxiosAdapter = async (config) => {
      if (config.url?.includes('/auth/refresh')) {
        refreshCount += 1
        return makeAxiosResponse(config, 200, {
          access_token: `rotated-jwt-${refreshCount}`,
          token_type: 'bearer',
          expires_in: 900,
          user: EMPLOYEE_USER,
        })
      }
      if (config.url?.includes('/users/me')) {
        getMeAttempts += 1
        if (getMeAttempts === 1) {
          return Promise.reject(
            makeAxiosError(config, 401, {
              detail: 'Signature has expired',
              code: 'authentication_failed',
            }),
          )
        }
        return makeAxiosResponse(config, 200, EMPLOYEE_USER)
      }
      return makeAxiosResponse(config, 200, {})
    }
    apiClient.defaults.adapter = adapter

    const meRes = await apiClient.get<User>('/users/me')
    expect(meRes.data.email).toBe(EMPLOYEE_USER.email)
    expect(refreshCount).toBe(1)
    expect(getMeAttempts).toBe(2)
    expect(getAccessToken()).toBe('rotated-jwt-1')
  })
})
