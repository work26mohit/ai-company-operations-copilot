import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { CheckCircle2, Circle, KeyRound } from 'lucide-react'
import { Button } from '../ui/Button'
import { PasswordInput } from './PasswordInput'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'
import { authService } from '../../services/auth/authService'
import { setPasswordChangedNotice } from '../../services/auth/tokenStore'
import { extractApiErrorMessage } from '../../utils/errors'

export function validatePasswordStrengthClient(password: string): string | null {
  if (password.length < 8) {
    return 'Password must be at least 8 characters'
  }
  if (password.length > 128) {
    return 'Password must be at most 128 characters'
  }
  if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) {
    return 'Password must include at least one letter and one number'
  }
  return null
}

interface ChangePasswordErrors {
  currentPassword?: string
  newPassword?: string
  confirmPassword?: string
  form?: string
}

export function ChangePasswordForm({
  submitLabel = 'Update Password',
}: {
  submitLabel?: string
}) {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [errors, setErrors] = useState<ChangePasswordErrors>({})
  const [isSubmitting, setIsSubmitting] = useState(false)

  const { clearSession } = useAuth()
  const { showToast } = useToast()
  const navigate = useNavigate()

  const hasMinLen = newPassword.length >= 8 && newPassword.length <= 128
  const hasLetter = /[A-Za-z]/.test(newPassword)
  const hasNumber = /\d/.test(newPassword)
  const notReused = newPassword.length > 0 && newPassword !== currentPassword
  const matchesConfirm = confirmPassword.length > 0 && newPassword === confirmPassword

  const validate = (): ChangePasswordErrors => {
    const next: ChangePasswordErrors = {}
    if (!currentPassword) {
      next.currentPassword = 'Current password is required'
    }
    const strengthErr = validatePasswordStrengthClient(newPassword)
    if (strengthErr) {
      next.newPassword = strengthErr
    } else if (newPassword === currentPassword) {
      next.newPassword = 'New password must differ from your current password'
    }
    if (confirmPassword !== newPassword) {
      next.confirmPassword = 'Passwords do not match'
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
      await authService.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
        confirm_password: confirmPassword,
      })
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      const successMessage =
        'Your password was changed successfully. Please sign in again with your new password.'
      setPasswordChangedNotice(successMessage)
      clearSession()
      showToast('Password updated. Please sign in with your new password.', 'success')
      navigate('/login', {
        replace: true,
        state: { passwordChangedMessage: successMessage },
      })
    } catch (err) {
      const message = extractApiErrorMessage(err, 'Unable to update password')
      setErrors({ form: message })
      showToast(message, 'error')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
      {errors.form && (
        <div
          role="alert"
          className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
        >
          {errors.form}
        </div>
      )}

      <PasswordInput
        label="Current Password"
        name="currentPassword"
        autoComplete="current-password"
        placeholder="Enter current password"
        value={currentPassword}
        onChange={(e) => setCurrentPassword(e.target.value)}
        error={errors.currentPassword}
      />

      <div className="grid gap-4 sm:grid-cols-2">
        <PasswordInput
          label="New Password"
          name="newPassword"
          autoComplete="new-password"
          placeholder="Minimum 8 characters"
          value={newPassword}
          onChange={(e) => setNewPassword(e.target.value)}
          error={errors.newPassword}
        />
        <PasswordInput
          label="Confirm New Password"
          name="confirmPassword"
          autoComplete="new-password"
          placeholder="Re-enter new password"
          value={confirmPassword}
          onChange={(e) => setConfirmPassword(e.target.value)}
          error={errors.confirmPassword}
        />
      </div>

      <div className="rounded-lg border border-slate-200 bg-slate-50 p-3.5 text-xs text-slate-600">
        <p className="mb-2 font-semibold text-slate-700">Password requirements</p>
        <ul className="grid gap-1.5 sm:grid-cols-2">
          {[
            { ok: hasMinLen, text: '8 to 128 characters' },
            { ok: hasLetter, text: 'At least one letter (A-Z, a-z)' },
            { ok: hasNumber, text: 'At least one number (0-9)' },
            { ok: notReused, text: 'Different from current password' },
            { ok: matchesConfirm, text: 'Confirmation matches' },
          ].map((rule) => (
            <li key={rule.text} className="flex items-center gap-1.5">
              {rule.ok ? (
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
              ) : (
                <Circle className="h-3.5 w-3.5 shrink-0 text-slate-400" />
              )}
              <span className={rule.ok ? 'text-emerald-700' : 'text-slate-600'}>
                {rule.text}
              </span>
            </li>
          ))}
        </ul>
      </div>

      <div className="flex items-center justify-between gap-4 pt-1">
        <p className="text-xs text-slate-500">
          Changing your password revokes all active sessions and signs you out.
        </p>
        <Button type="submit" isLoading={isSubmitting}>
          <KeyRound className="h-4 w-4" />
          <span>{submitLabel}</span>
        </Button>
      </div>
    </form>
  )
}
