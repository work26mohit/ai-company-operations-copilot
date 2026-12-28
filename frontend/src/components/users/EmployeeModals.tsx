import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { AlertTriangle, KeyRound, ShieldAlert, UserPlus, X } from 'lucide-react'
import { Button } from '../ui/Button'
import { Input } from '../ui/Input'
import { PasswordInput } from '../security/PasswordInput'
import { validatePasswordStrengthClient } from '../security/ChangePasswordForm'
import type { User } from '../../types/auth'
import { adminUserService } from '../../services/users/adminUserService'
import { extractApiErrorMessage } from '../../utils/errors'

function ModalShell({
  title,
  subtitle,
  onClose,
  children,
}: {
  title: string
  subtitle?: string
  onClose: () => void
  children: ReactNode
}) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
      role="presentation"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="modal-heading"
        className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white shadow-xl"
      >
        <div className="flex items-start justify-between gap-4 border-b border-slate-100 px-6 py-4">
          <div>
            <h2 id="modal-heading" className="text-lg font-semibold text-slate-900">
              {title}
            </h2>
            {subtitle && <p className="mt-0.5 text-sm text-slate-500">{subtitle}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close dialog"
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
          >
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className="p-6">{children}</div>
      </div>
    </div>
  )
}

interface CreateErrors {
  fullName?: string
  email?: string
  temporaryPassword?: string
  confirmTemporaryPassword?: string
  form?: string
}

export function EmployeeCreateModal({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (created: User) => void
}) {
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [temporaryPassword, setTemporaryPassword] = useState('')
  const [confirmTemporaryPassword, setConfirmTemporaryPassword] = useState('')
  const [mustChangePassword, setMustChangePassword] = useState(true)
  const [errors, setErrors] = useState<CreateErrors>({})
  const [isSubmitting, setIsSubmitting] = useState(false)

  const validate = (): CreateErrors => {
    const next: CreateErrors = {}
    const cleanedName = fullName.trim()
    const cleanedEmail = email.trim()
    if (cleanedName.length < 2) {
      next.fullName = 'Full name must be at least 2 characters'
    }
    if (!cleanedEmail) {
      next.email = 'Email is required'
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(cleanedEmail)) {
      next.email = 'Enter a valid email address'
    }
    const pwErr = validatePasswordStrengthClient(temporaryPassword)
    if (pwErr) {
      next.temporaryPassword = pwErr
    }
    if (confirmTemporaryPassword !== temporaryPassword) {
      next.confirmTemporaryPassword = 'Passwords do not match'
    }
    return next
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    const nextErrors = validate()
    if (Object.keys(nextErrors).length > 0) {
      setErrors(nextErrors)
      return
    }
    setErrors({})
    setIsSubmitting(true)
    try {
      const created = await adminUserService.createEmployee({
        full_name: fullName.trim(),
        email: email.trim().toLowerCase(),
        temporary_password: temporaryPassword,
        confirm_temporary_password: confirmTemporaryPassword,
        must_change_password: mustChangePassword,
      })
      setTemporaryPassword('')
      setConfirmTemporaryPassword('')
      onCreated(created)
    } catch (err) {
      setErrors({ form: extractApiErrorMessage(err, 'Failed to create employee account') })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <ModalShell
      title="Add Employee Account"
      subtitle="Provision a standard employee account. Role is enforced as Employee on the server."
      onClose={onClose}
    >
      <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
        {errors.form && (
          <div
            role="alert"
            className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            {errors.form}
          </div>
        )}

        <Input
          label="Full Name"
          name="fullName"
          placeholder="Jordan Taylor"
          value={fullName}
          onChange={(e) => setFullName(e.target.value)}
          error={errors.fullName}
        />

        <Input
          label="Work Email"
          name="email"
          type="email"
          placeholder="jordan.taylor@company.com"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          error={errors.email}
        />

        <PasswordInput
          label="Temporary Password"
          name="temporaryPassword"
          autoComplete="new-password"
          placeholder="At least 8 chars with letter and number"
          value={temporaryPassword}
          onChange={(e) => setTemporaryPassword(e.target.value)}
          error={errors.temporaryPassword}
        />

        <PasswordInput
          label="Confirm Temporary Password"
          name="confirmTemporaryPassword"
          autoComplete="new-password"
          placeholder="Re-enter temporary password"
          value={confirmTemporaryPassword}
          onChange={(e) => setConfirmTemporaryPassword(e.target.value)}
          error={errors.confirmTemporaryPassword}
        />

        <label className="flex items-start gap-2.5 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-700">
          <input
            type="checkbox"
            checked={mustChangePassword}
            onChange={(e) => setMustChangePassword(e.target.checked)}
            className="mt-0.5 h-4 w-4 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
          />
          <span>
            <span className="font-medium text-slate-900">
              Require password change on first login
            </span>
            <span className="block text-xs text-slate-500">
              Recommended: restricts workspace APIs until the employee sets their own password.
            </span>
          </span>
        </label>

        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" isLoading={isSubmitting}>
            <UserPlus className="h-4 w-4" />
            <span>Create Employee</span>
          </Button>
        </div>
      </form>
    </ModalShell>
  )
}

interface ResetErrors {
  adminCurrentPassword?: string
  newTemporaryPassword?: string
  confirmTemporaryPassword?: string
  form?: string
}

export function ResetPasswordModal({
  targetUser,
  onClose,
  onResetComplete,
}: {
  targetUser: User
  onClose: () => void
  onResetComplete: (updated: User) => void
}) {
  const [adminCurrentPassword, setAdminCurrentPassword] = useState('')
  const [newTemporaryPassword, setNewTemporaryPassword] = useState('')
  const [confirmTemporaryPassword, setConfirmTemporaryPassword] = useState('')
  const [errors, setErrors] = useState<ResetErrors>({})
  const [isSubmitting, setIsSubmitting] = useState(false)

  const validate = (): ResetErrors => {
    const next: ResetErrors = {}
    if (!adminCurrentPassword) {
      next.adminCurrentPassword = 'Your administrator password is required to authorize resets'
    }
    const pwErr = validatePasswordStrengthClient(newTemporaryPassword)
    if (pwErr) {
      next.newTemporaryPassword = pwErr
    }
    if (confirmTemporaryPassword !== newTemporaryPassword) {
      next.confirmTemporaryPassword = 'Passwords do not match'
    }
    return next
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    const nextErrors = validate()
    if (Object.keys(nextErrors).length > 0) {
      setErrors(nextErrors)
      return
    }
    setErrors({})
    setIsSubmitting(true)
    try {
      const res = await adminUserService.resetEmployeePassword(targetUser.id, {
        admin_current_password: adminCurrentPassword,
        new_temporary_password: newTemporaryPassword,
        confirm_temporary_password: confirmTemporaryPassword,
      })
      setAdminCurrentPassword('')
      setNewTemporaryPassword('')
      setConfirmTemporaryPassword('')
      onResetComplete(res.user)
    } catch (err) {
      setErrors({ form: extractApiErrorMessage(err, 'Failed to reset employee password') })
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <ModalShell
      title="Reset Employee Password"
      subtitle={`Issuing a temporary password for ${targetUser.full_name} (${targetUser.email}).`}
      onClose={onClose}
    >
      <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
          Resetting immediately revokes all active access and refresh sessions for this employee and
          forces a password change on next sign-in.
        </div>

        {errors.form && (
          <div
            role="alert"
            className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            {errors.form}
          </div>
        )}

        <PasswordInput
          label="Your Administrator Password"
          name="adminCurrentPassword"
          autoComplete="current-password"
          placeholder="Confirm your admin password"
          value={adminCurrentPassword}
          onChange={(e) => setAdminCurrentPassword(e.target.value)}
          error={errors.adminCurrentPassword}
        />

        <PasswordInput
          label="New Temporary Password"
          name="newTemporaryPassword"
          autoComplete="new-password"
          placeholder="At least 8 chars with letter and number"
          value={newTemporaryPassword}
          onChange={(e) => setNewTemporaryPassword(e.target.value)}
          error={errors.newTemporaryPassword}
        />

        <PasswordInput
          label="Confirm Temporary Password"
          name="confirmTemporaryPassword"
          autoComplete="new-password"
          placeholder="Re-enter temporary password"
          value={confirmTemporaryPassword}
          onChange={(e) => setConfirmTemporaryPassword(e.target.value)}
          error={errors.confirmTemporaryPassword}
        />

        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" isLoading={isSubmitting}>
            <KeyRound className="h-4 w-4" />
            <span>Reset Password</span>
          </Button>
        </div>
      </form>
    </ModalShell>
  )
}

export function StatusConfirmModal({
  targetUser,
  nextActive,
  onClose,
  onConfirmed,
}: {
  targetUser: User
  nextActive: boolean
  onClose: () => void
  onConfirmed: (updated: User) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)

  const handleConfirm = async () => {
    setError(null)
    setIsSubmitting(true)
    try {
      const updated = await adminUserService.updateUserStatus(targetUser.id, {
        is_active: nextActive,
      })
      onConfirmed(updated)
    } catch (err) {
      setError(extractApiErrorMessage(err, 'Unable to update employee status'))
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <ModalShell
      title={nextActive ? 'Activate Employee Account' : 'Deactivate Employee Account'}
      subtitle={`${targetUser.full_name} (${targetUser.email})`}
      onClose={onClose}
    >
      <div className="space-y-4">
        {!nextActive ? (
          <div className="flex items-start gap-3 rounded-lg border border-rose-200 bg-rose-50 p-3.5 text-sm text-rose-800">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-600" />
            <div>
              <p className="font-semibold">Immediate access revocation</p>
              <p className="mt-1 text-xs leading-relaxed">
                Deactivating immediately revokes all refresh and access tokens and blocks login.
                Existing documents, conversations, approvals, evaluations, and audit history remain
                preserved. Reactivation later will not restore old sessions.
              </p>
            </div>
          </div>
        ) : (
          <div className="flex items-start gap-3 rounded-lg border border-indigo-200 bg-indigo-50 p-3.5 text-sm text-indigo-900">
            <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-indigo-600" />
            <div>
              <p className="font-semibold">Re-enable workspace login</p>
              <p className="mt-1 text-xs leading-relaxed">
                The employee will be permitted to sign in again with a fresh session. Previously
                revoked sessions remain permanently invalidated.
              </p>
            </div>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            {error}
          </div>
        )}

        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="button"
            variant={nextActive ? 'primary' : 'danger'}
            isLoading={isSubmitting}
            onClick={() => void handleConfirm()}
          >
            {nextActive ? 'Confirm Activation' : 'Confirm Deactivation'}
          </Button>
        </div>
      </div>
    </ModalShell>
  )
}
