import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { App } from '../app/App'
import { authService } from '../services/auth/authService'
import { clearAccessToken, getAccessToken, setAccessToken } from '../services/auth/tokenStore'
import { adminUserService } from '../services/users/adminUserService'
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
    changePassword: vi.fn(),
  },
}))

vi.mock('../services/users/adminUserService', () => ({
  adminUserService: {
    listUsers: vi.fn(),
    createEmployee: vi.fn(),
    updateUserStatus: vi.fn(),
    resetEmployeePassword: vi.fn(),
  },
}))

const mockedAuth = vi.mocked(authService)
const mockedAdminUsers = vi.mocked(adminUserService)

const ADMIN_USER: User = {
  id: 'admin-1111',
  email: 'admin@company.com',
  full_name: 'Platform Admin',
  role: 'admin',
  is_active: true,
  must_change_password: false,
  created_at: '2026-12-10T00:00:00Z',
  updated_at: '2026-12-10T00:00:00Z',
}

const EMPLOYEE_USER: User = {
  id: 'emp-2222',
  email: 'jordan@company.com',
  full_name: 'Jordan Taylor',
  role: 'employee',
  is_active: true,
  must_change_password: false,
  created_at: '2026-12-11T00:00:00Z',
  updated_at: '2026-12-11T00:00:00Z',
}

const RESTRICTED_EMPLOYEE: User = {
  ...EMPLOYEE_USER,
  must_change_password: true,
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  )
}

describe('Phase 11 — Account Security & Employee Management UI', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    clearAccessToken()
    window.localStorage.clear()
    mockedAuth.getAuthConfig.mockResolvedValue({ public_registration_enabled: false })
    mockedAuth.getHealth.mockResolvedValue({
      status: 'healthy',
      environment: 'production',
      dependencies: { database: 'ok', redis: 'ok' },
    })
    mockedAuth.listUsers.mockResolvedValue({ items: [ADMIN_USER, EMPLOYEE_USER], total: 2 })
    mockedAuth.logout.mockImplementation(async () => {
      clearAccessToken()
    })
  })

  it('shows User Management link only to admins and blocks direct employee access', async () => {
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'emp-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: EMPLOYEE_USER,
    })

    renderAt('/users')
    expect(await screen.findByText(/administrator access required/i)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /user management/i })).not.toBeInTheDocument()
    expect(mockedAdminUsers.listUsers).not.toHaveBeenCalled()
  })

  it('supports listing, search/status filtering, pagination, loading & error retry in User Management', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'admin-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: ADMIN_USER,
    })

    mockedAdminUsers.listUsers
      .mockRejectedValueOnce(new Error('Database connection hiccup'))
      .mockResolvedValueOnce({
        items: [ADMIN_USER, EMPLOYEE_USER],
        total: 12,
        limit: 10,
        offset: 0,
      })
      .mockResolvedValueOnce({
        items: [EMPLOYEE_USER],
        total: 12,
        limit: 10,
        offset: 10,
      })

    renderAt('/users')
    expect(await screen.findByRole('link', { name: /user management/i })).toBeInTheDocument()
    expect(await screen.findByRole('alert')).toHaveTextContent(/database connection hiccup/i)

    await user.click(screen.getByRole('button', { name: /retry/i }))
    expect(await screen.findByText('jordan@company.com')).toBeInTheDocument()
    expect(screen.getByText(/protected \(admin\)/i)).toBeInTheDocument()

    // Pagination Next calls offset 10.
    await user.click(screen.getByRole('button', { name: /next/i }))
    await waitFor(() => {
      expect(mockedAdminUsers.listUsers).toHaveBeenLastCalledWith({
        search: '',
        status: 'all',
        limit: 10,
        offset: 10,
      })
    })
  })

  it('validates Add Employee form, provisions employee cleanly, and resets/toggles status with confirmation', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'admin-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: ADMIN_USER,
    })

    const createdEmp: User = {
      ...EMPLOYEE_USER,
      id: 'emp-3333',
      email: 'sam@company.com',
      full_name: 'Sam Rivera',
      must_change_password: true,
    }
    mockedAdminUsers.listUsers
      .mockResolvedValueOnce({ items: [ADMIN_USER, EMPLOYEE_USER], total: 2, limit: 10, offset: 0 })
      .mockResolvedValueOnce({
        items: [ADMIN_USER, createdEmp, EMPLOYEE_USER],
        total: 3,
        limit: 10,
        offset: 0,
      })
      .mockResolvedValueOnce({
        items: [ADMIN_USER, createdEmp, { ...EMPLOYEE_USER, must_change_password: true }],
        total: 3,
        limit: 10,
        offset: 0,
      })
      .mockResolvedValueOnce({
        items: [ADMIN_USER, createdEmp, { ...EMPLOYEE_USER, is_active: false }],
        total: 3,
        limit: 10,
        offset: 0,
      })

    mockedAdminUsers.createEmployee.mockResolvedValueOnce(createdEmp)
    mockedAdminUsers.resetEmployeePassword.mockResolvedValueOnce({
      message: 'Employee password reset successfully.',
      user: { ...EMPLOYEE_USER, must_change_password: true },
    })
    mockedAdminUsers.updateUserStatus.mockResolvedValueOnce({
      ...EMPLOYEE_USER,
      is_active: false,
    })

    renderAt('/users')
    expect(await screen.findByText('jordan@company.com')).toBeInTheDocument()

    // Open Add Employee modal and verify default checkbox + validation.
    await user.click(screen.getByRole('button', { name: /add employee/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('checkbox')).toBeChecked()

    await user.click(within(dialog).getByRole('button', { name: /create employee/i }))
    expect(within(dialog).getByText(/full name must be at least 2 characters/i)).toBeInTheDocument()
    expect(mockedAdminUsers.createEmployee).not.toHaveBeenCalled()

    await user.type(within(dialog).getByLabelText(/full name/i), 'Sam Rivera')
    await user.type(within(dialog).getByLabelText(/work email/i), 'sam@company.com')
    await user.type(within(dialog).getByLabelText(/^temporary password$/i), 'TempPass123')
    await user.type(within(dialog).getByLabelText(/^confirm temporary password$/i), 'TempPass123')
    await user.click(within(dialog).getByRole('button', { name: /create employee/i }))

    await waitFor(() => {
      expect(mockedAdminUsers.createEmployee).toHaveBeenCalledWith({
        full_name: 'Sam Rivera',
        email: 'sam@company.com',
        temporary_password: 'TempPass123',
        confirm_temporary_password: 'TempPass123',
        must_change_password: true,
      })
    })
    expect(await screen.findByText('sam@company.com')).toBeInTheDocument()

    // Reset Password modal requires admin password confirmation.
    await user.click(screen.getByRole('button', { name: 'Reset password for jordan@company.com' }))
    const resetDialog = await screen.findByRole('dialog')
    await user.click(within(resetDialog).getByRole('button', { name: /reset password/i }))
    expect(
      within(resetDialog).getByText(/your administrator password is required/i),
    ).toBeInTheDocument()

    await user.type(within(resetDialog).getByLabelText(/^your administrator password$/i), 'AdminPass1')
    await user.type(within(resetDialog).getByLabelText(/^new temporary password$/i), 'ResetPass22')
    await user.type(within(resetDialog).getByLabelText(/^confirm temporary password$/i), 'ResetPass22')
    await user.click(within(resetDialog).getByRole('button', { name: /reset password/i }))
    await waitFor(() => {
      expect(mockedAdminUsers.resetEmployeePassword).toHaveBeenCalledWith(EMPLOYEE_USER.id, {
        admin_current_password: 'AdminPass1',
        new_temporary_password: 'ResetPass22',
        confirm_temporary_password: 'ResetPass22',
      })
    })

    // Deactivate confirmation dialog requires explicit confirmation.
    await user.click(screen.getByRole('button', { name: 'Deactivate jordan@company.com' }))
    const confirmDialog = await screen.findByRole('dialog')
    expect(within(confirmDialog).getByText(/immediate access revocation/i)).toBeInTheDocument()
    await user.click(within(confirmDialog).getByRole('button', { name: /confirm deactivation/i }))
    await waitFor(() => {
      expect(mockedAdminUsers.updateUserStatus).toHaveBeenCalledWith(EMPLOYEE_USER.id, {
        is_active: false,
      })
    })
  })

  it('validates Account Security password change on Settings page and clears session on success', async () => {
    const user = userEvent.setup()
    setAccessToken('active-jwt')
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'active-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: EMPLOYEE_USER,
    })
    mockedAuth.changePassword.mockResolvedValueOnce({
      message: 'Password changed successfully. Please sign in again.',
    })

    renderAt('/profile')
    expect(await screen.findByRole('heading', { name: /account & settings/i })).toBeInTheDocument()
    expect(screen.getByText('Account Security')).toBeInTheDocument()

    // Password visibility toggle works cleanly.
    const currentInput = screen.getByLabelText(/^current password$/i) as HTMLInputElement
    expect(currentInput.type).toBe('password')
    await user.click(screen.getByRole('button', { name: 'Show Current Password' }))
    expect(currentInput.type).toBe('text')

    // Validation rejects mismatch and password reuse without API call.
    await user.type(currentInput, 'EmpPass123')
    await user.type(screen.getByLabelText(/^new password$/i), 'EmpPass123')
    await user.type(screen.getByLabelText(/^confirm new password$/i), 'Different123')
    await user.click(screen.getByRole('button', { name: /update password/i }))
    expect(screen.getByText(/new password must differ from your current password/i)).toBeInTheDocument()
    expect(screen.getByText(/passwords do not match/i)).toBeInTheDocument()
    expect(mockedAuth.changePassword).not.toHaveBeenCalled()

    await user.clear(screen.getByLabelText(/^new password$/i))
    await user.clear(screen.getByLabelText(/^confirm new password$/i))
    await user.type(screen.getByLabelText(/^new password$/i), 'StrongNewPass99')
    await user.type(screen.getByLabelText(/^confirm new password$/i), 'StrongNewPass99')
    await user.click(screen.getByRole('button', { name: /update password/i }))

    await waitFor(() => {
      expect(mockedAuth.changePassword).toHaveBeenCalledWith({
        current_password: 'EmpPass123',
        new_password: 'StrongNewPass99',
        confirm_password: 'StrongNewPass99',
      })
    })
    expect(
      await screen.findByText(/your password was changed successfully/i),
    ).toBeInTheDocument()
    expect(getAccessToken()).toBeNull()
    expect(window.localStorage.length).toBe(0)
  })

  it('forces redirect to /change-password on login and blocks normal dashboard routes until changed', async () => {
    const user = userEvent.setup()
    mockedAuth.restoreSession.mockResolvedValueOnce(null)
    mockedAuth.login.mockImplementationOnce(async () => {
      setAccessToken('restricted-jwt')
      return {
        access_token: 'restricted-jwt',
        token_type: 'bearer',
        expires_in: 900,
        user: RESTRICTED_EMPLOYEE,
      }
    })

    renderAt('/login')
    await user.type(await screen.findByLabelText(/work email/i), RESTRICTED_EMPLOYEE.email)
    await user.type(screen.getByLabelText(/password/i), 'TempReset999')
    await user.click(screen.getByRole('button', { name: /sign in/i }))

    expect(
      await screen.findByRole('heading', { name: /password change required/i }),
    ).toBeInTheDocument()

    // Direct navigation to /dashboard while restricted redirects back to /change-password.
    mockedAuth.restoreSession.mockResolvedValueOnce({
      access_token: 'restricted-jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: RESTRICTED_EMPLOYEE,
    })
    renderAt('/dashboard')
    const headings = await screen.findAllByRole('heading', { name: /password change required/i })
    expect(headings.length).toBeGreaterThan(0)
  })
})
