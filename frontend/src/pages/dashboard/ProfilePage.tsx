import { ChangePasswordForm } from '../../components/security/ChangePasswordForm'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'
import { extractApiErrorMessage } from '../../utils/errors'
import { useState } from 'react'

export function ProfilePage() {
  const { user, refreshUser } = useAuth()
  const { showToast } = useToast()
  const [isRefreshing, setIsRefreshing] = useState(false)

  const handleRefreshProfile = async () => {
    setIsRefreshing(true)
    try {
      await refreshUser()
      showToast('Profile synchronized from server', 'success')
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Failed to refresh profile'), 'error')
    } finally {
      setIsRefreshing(false)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Account & Settings</h1>
          <p className="mt-1 text-sm text-slate-600">
            Authenticated identity details loaded from `/api/v1/users/me`.
          </p>
        </div>
        <Button
          variant="secondary"
          isLoading={isRefreshing}
          onClick={() => void handleRefreshProfile()}
        >
          Sync Profile
        </Button>
      </div>

      <Card title="User Profile">
        <dl className="divide-y divide-slate-100 text-sm">
          <div className="flex flex-col gap-1 py-3 sm:flex-row sm:justify-between">
            <dt className="font-medium text-slate-500">User ID</dt>
            <dd className="font-mono text-slate-900">{user?.id}</dd>
          </div>
          <div className="flex flex-col gap-1 py-3 sm:flex-row sm:justify-between">
            <dt className="font-medium text-slate-500">Full Name</dt>
            <dd className="font-medium text-slate-900">{user?.full_name}</dd>
          </div>
          <div className="flex flex-col gap-1 py-3 sm:flex-row sm:justify-between">
            <dt className="font-medium text-slate-500">Email</dt>
            <dd className="text-slate-900">{user?.email}</dd>
          </div>
          <div className="flex flex-col gap-1 py-3 sm:flex-row sm:justify-between">
            <dt className="font-medium text-slate-500">Role</dt>
            <dd>
              <Badge variant={user?.role === 'admin' ? 'indigo' : 'slate'}>{user?.role}</Badge>
            </dd>
          </div>
          <div className="flex flex-col gap-1 py-3 sm:flex-row sm:justify-between">
            <dt className="font-medium text-slate-500">Account Status</dt>
            <dd>
              <Badge variant={user?.is_active ? 'emerald' : 'rose'}>
                {user?.is_active ? 'Active' : 'Inactive'}
              </Badge>
            </dd>
          </div>
          <div className="flex flex-col gap-1 py-3 sm:flex-row sm:justify-between">
            <dt className="font-medium text-slate-500">Member Since</dt>
            <dd className="text-slate-700">
              {user?.created_at ? new Date(user.created_at).toLocaleString() : '-'}
            </dd>
          </div>
        </dl>
      </Card>

      <Card
        title="Account Security"
        description="Update your password regularly. All existing sessions are revoked immediately on change."
      >
        <ChangePasswordForm />
      </Card>
    </div>
  )
}
