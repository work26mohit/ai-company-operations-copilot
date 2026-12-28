import { Link, Navigate, Outlet, useLocation } from 'react-router-dom'
import { ShieldAlert } from 'lucide-react'
import { LoadingScreen } from '../components/common/LoadingScreen'
import { Card } from '../components/ui/Card'
import { useAuth } from '../hooks/useAuth'

export function AdminRoute() {
  const { user, isAuthenticated, isInitializing } = useAuth()
  const location = useLocation()

  if (isInitializing) {
    return <LoadingScreen message="Verifying administrator access..." />
  }

  if (!isAuthenticated || !user) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }

  if (user.role !== 'admin') {
    return (
      <div className="mx-auto max-w-xl py-10">
        <Card>
          <div role="alert" className="flex flex-col items-start gap-4">
            <div className="flex items-center gap-3">
              <div className="rounded-lg bg-rose-50 p-2.5 text-rose-600">
                <ShieldAlert className="h-5 w-5" />
              </div>
              <div>
                <h1 className="text-lg font-semibold text-slate-900">
                  Administrator Access Required
                </h1>
                <p className="text-xs font-medium text-rose-700">HTTP 403 — Access Restricted</p>
              </div>
            </div>
            <p className="text-sm text-slate-600">
              AI evaluation, user management, organization-wide analytics, and observability trace
              views are restricted to administrator accounts. Your current workspace role does not
              have permission to access this route.
            </p>
            <Link
              to="/dashboard"
              className="inline-flex items-center rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              Return to Overview
            </Link>
          </div>
        </Card>
      </div>
    )
  }

  return <Outlet />
}
