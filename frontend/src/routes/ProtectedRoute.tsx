import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { LoadingScreen } from '../components/common/LoadingScreen'
import { useAuth } from '../hooks/useAuth'

export function ProtectedRoute() {
  const { user, isAuthenticated, isInitializing } = useAuth()
  const location = useLocation()

  if (isInitializing) {
    return <LoadingScreen message="Verifying your session..." />
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }

  const mustChange = Boolean(user?.must_change_password)
  if (mustChange && location.pathname !== '/change-password') {
    return <Navigate to="/change-password" replace />
  }
  if (!mustChange && location.pathname === '/change-password') {
    return <Navigate to="/dashboard" replace />
  }

  return <Outlet />
}
