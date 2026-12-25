import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Lock, UserPlus } from 'lucide-react'
import { Button } from '../../components/ui/Button'
import { Input } from '../../components/ui/Input'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'
import { authService } from '../../services/auth/authService'
import { extractApiErrorMessage } from '../../utils/errors'

interface RegisterErrors {
  fullName?: string
  email?: string
  password?: string
  confirmPassword?: string
  form?: string
}

export function RegisterPage() {
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [errors, setErrors] = useState<RegisterErrors>({})
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [publicRegistrationEnabled, setPublicRegistrationEnabled] = useState<boolean | null>(null)

  const { register } = useAuth()
  const { showToast } = useToast()
  const navigate = useNavigate()

  useEffect(() => {
    let active = true
    const loadConfig = async () => {
      try {
        if (typeof authService.getAuthConfig !== 'function') {
          if (active) setPublicRegistrationEnabled(true)
          return
        }
        const cfg = await authService.getAuthConfig()
        if (active) setPublicRegistrationEnabled(Boolean(cfg.public_registration_enabled))
      } catch {
        if (active) setPublicRegistrationEnabled(false)
      }
    }
    void loadConfig()
    return () => {
      active = false
    }
  }, [])

  const validate = (): RegisterErrors => {
    const next: RegisterErrors = {}
    const trimmedName = fullName.trim()
    const trimmedEmail = email.trim()

    if (trimmedName.length < 2) {
      next.fullName = 'Full name must be at least 2 characters'
    }
    if (!trimmedEmail) {
      next.email = 'Email is required'
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      next.email = 'Enter a valid email address'
    }
    if (password.length < 8) {
      next.password = 'Password must be at least 8 characters'
    } else if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) {
      next.password = 'Password must contain at least one letter and one number'
    }
    if (confirmPassword !== password) {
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
      await register({
        full_name: fullName.trim(),
        email: email.trim(),
        password,
      })
      showToast('Account created! Please sign in.', 'success')
      navigate('/login', { replace: true })
    } catch (err) {
      const message = extractApiErrorMessage(err, 'Registration failed')
      setErrors({ form: message })
      showToast(message, 'error')
    } finally {
      setIsSubmitting(false)
    }
  }

  if (publicRegistrationEnabled === null) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
        <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500 shadow-sm">
          Checking registration policy...
        </div>
      </div>
    )
  }

  if (publicRegistrationEnabled === false) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
        <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
          <div className="mb-4 flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-700 text-white">
              <Lock className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-slate-900">Public Registration Disabled</h1>
              <p className="text-sm text-slate-500">AI Company Operations Platform</p>
            </div>
          </div>
          <p className="text-sm text-slate-600">
            Self-service registration is disabled in this environment. Please sign in with an
            administrator-issued demonstration or employee account.
          </p>
          <div className="mt-6">
            <Link
              to="/login"
              className="inline-flex w-full items-center justify-center rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-700"
            >
              Back to Sign In
            </Link>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="mb-6 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 text-white">
            <UserPlus className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-slate-900">Create Employee Account</h1>
            <p className="text-sm text-slate-500">AI Company Operations Platform</p>
          </div>
        </div>

        {errors.form && (
          <div
            role="alert"
            className="mb-4 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            {errors.form}
          </div>
        )}

        <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
          <Input
            label="Full Name"
            name="full_name"
            type="text"
            autoComplete="name"
            placeholder="Alex Morgan"
            value={fullName}
            onChange={(e) => setFullName(e.target.value)}
            error={errors.fullName}
          />
          <Input
            label="Work Email"
            name="email"
            type="email"
            autoComplete="email"
            placeholder="alex@company.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            error={errors.email}
          />
          <Input
            label="Password"
            name="password"
            type="password"
            autoComplete="new-password"
            placeholder="Minimum 8 chars, letters & numbers"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            error={errors.password}
          />
          <Input
            label="Confirm Password"
            name="confirm_password"
            type="password"
            autoComplete="new-password"
            placeholder="Repeat your password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            error={errors.confirmPassword}
          />
          <Button type="submit" isLoading={isSubmitting} className="w-full">
            {isSubmitting ? 'Creating account...' : 'Create Account'}
          </Button>
        </form>

        <p className="mt-6 text-center text-sm text-slate-600">
          Already have an account?{' '}
          <Link to="/login" className="font-semibold text-indigo-600 hover:text-indigo-700">
            Sign in
          </Link>
        </p>
      </div>
    </div>
  )
}
