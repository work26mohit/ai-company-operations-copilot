import { useEffect, useState, type FormEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ShieldCheck } from 'lucide-react'
import { Button } from '../../components/ui/Button'
import { Input } from '../../components/ui/Input'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'
import { authService } from '../../services/auth/authService'
import { consumePasswordChangedNotice } from '../../services/auth/tokenStore'
import { extractApiErrorMessage } from '../../utils/errors'

interface LoginErrors {
  email?: string
  password?: string
  form?: string
}

export function LoginPage() {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<LoginErrors>({})
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [publicRegistrationEnabled, setPublicRegistrationEnabled] = useState<boolean | null>(null)

  const { login } = useAuth()
  const { showToast } = useToast()
  const navigate = useNavigate()
  const location = useLocation()
  const locationState = location.state as {
    from?: string
    passwordChangedMessage?: string
  } | null
  const redirectTarget = locationState?.from || '/dashboard'
  const [passwordChangedMessage] = useState<string | null>(
    () => locationState?.passwordChangedMessage ?? consumePasswordChangedNotice(),
  )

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

  const validate = (): LoginErrors => {
    const next: LoginErrors = {}
    const trimmedEmail = email.trim()
    if (!trimmedEmail) {
      next.email = 'Email is required'
    } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      next.email = 'Enter a valid email address'
    }
    if (!password) {
      next.password = 'Password is required'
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
      const user = await login({ email: email.trim(), password })
      if (user.must_change_password) {
        showToast('Please set a new personal password to continue.', 'info')
        navigate('/change-password', { replace: true })
      } else {
        showToast(`Welcome back, ${user.full_name}`, 'success')
        navigate(redirectTarget, { replace: true })
      }
    } catch (err) {
      const message = extractApiErrorMessage(err, 'Unable to sign in')
      setErrors({ form: message })
      showToast(message, 'error')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
      <div className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="mb-6 flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 text-white">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-slate-900">Sign in to Ops Copilot</h1>
            <p className="text-sm text-slate-500">AI Company Operations Platform</p>
          </div>
        </div>

        {passwordChangedMessage && (
          <div
            role="status"
            className="mb-4 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800"
          >
            {passwordChangedMessage}
          </div>
        )}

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
            label="Work Email"
            name="email"
            type="email"
            autoComplete="email"
            placeholder="you@company.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            error={errors.email}
          />
          <Input
            label="Password"
            name="password"
            type="password"
            autoComplete="current-password"
            placeholder="Enter your password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            error={errors.password}
          />
          <Button type="submit" isLoading={isSubmitting} className="w-full">
            {isSubmitting ? 'Signing in...' : 'Sign In'}
          </Button>
        </form>

        {publicRegistrationEnabled === true && (
          <p className="mt-6 text-center text-sm text-slate-600">
            Need an employee account?{' '}
            <Link to="/register" className="font-semibold text-indigo-600 hover:text-indigo-700">
              Create an account
            </Link>
          </p>
        )}
        {publicRegistrationEnabled === false && (
          <p className="mt-6 text-center text-xs text-slate-500">
            Self-service registration is disabled. Sign in with an administrator-issued account.
          </p>
        )}
      </div>
    </div>
  )
}
