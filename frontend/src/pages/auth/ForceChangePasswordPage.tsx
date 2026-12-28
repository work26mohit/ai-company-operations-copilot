import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { LogOut, ShieldAlert } from 'lucide-react'
import { ChangePasswordForm } from '../../components/security/ChangePasswordForm'
import { Button } from '../../components/ui/Button'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'

export function ForceChangePasswordPage() {
  const [isLoggingOut, setIsLoggingOut] = useState(false)
  const { user, logout } = useAuth()
  const { showToast } = useToast()
  const navigate = useNavigate()

  const handleLogout = async () => {
    setIsLoggingOut(true)
    try {
      await logout()
      showToast('Signed out successfully', 'info')
      navigate('/login', { replace: true })
    } finally {
      setIsLoggingOut(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-12">
      <div className="w-full max-w-xl rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <div className="mb-6 flex items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-100 text-amber-700">
              <ShieldAlert className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-xl font-bold text-slate-900">Password Change Required</h1>
              <p className="text-sm text-slate-500">
                Signed in as <span className="font-medium text-slate-700">{user?.email}</span>
              </p>
            </div>
          </div>

          <Button
            type="button"
            variant="secondary"
            isLoading={isLoggingOut}
            onClick={() => void handleLogout()}
          >
            <LogOut className="h-4 w-4" />
            <span>Logout</span>
          </Button>
        </div>

        <div className="mb-6 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          Your account currently uses a temporary password provisioned or reset by an
          administrator. You must set a new personal password before accessing Ops Copilot tools
          or workspace data.
        </div>

        <ChangePasswordForm submitLabel="Set New Password & Sign In" />
      </div>
    </div>
  )
}
