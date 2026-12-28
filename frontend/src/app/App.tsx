import { lazy, Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { LoadingScreen } from '../components/common/LoadingScreen'
import { ToastContainer } from '../components/ui/ToastContainer'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'
import { DashboardLayout } from '../layouts/DashboardLayout'
import { LoginPage } from '../pages/auth/LoginPage'
import { ForceChangePasswordPage } from '../pages/auth/ForceChangePasswordPage'
import { RegisterPage } from '../pages/auth/RegisterPage'
import { AssistantPage } from '../pages/assistant/AssistantPage'
import { ApprovalsPage } from '../pages/approvals/ApprovalsPage'
import { DashboardPage } from '../pages/dashboard/DashboardPage'
import { ProfilePage } from '../pages/dashboard/ProfilePage'
import { KnowledgeBasePage } from '../pages/knowledge/KnowledgeBasePage'
import { OperationsDataPage } from '../pages/operations/OperationsDataPage'
import { ResearchPage } from '../pages/research/ResearchPage'
import { NotFoundPage } from '../pages/NotFoundPage'
import { AdminRoute } from '../routes/AdminRoute'
import { ProtectedRoute } from '../routes/ProtectedRoute'
import { PublicOnlyRoute } from '../routes/PublicOnlyRoute'

const EvaluationsPage = lazy(() => import('../pages/evaluations/EvaluationsPage'))
const UsersPage = lazy(() => import('../pages/users/UsersPage'))

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/dashboard" replace />} />

      <Route element={<PublicOnlyRoute />}>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
      </Route>

      <Route element={<ProtectedRoute />}>
        <Route path="/change-password" element={<ForceChangePasswordPage />} />
        <Route element={<DashboardLayout />}>
          <Route path="/dashboard" element={<DashboardPage />} />
          <Route path="/assistant" element={<AssistantPage />} />
          <Route path="/conversations" element={<AssistantPage />} />
          <Route path="/approvals" element={<ApprovalsPage />} />
          <Route path="/knowledge" element={<KnowledgeBasePage />} />
          <Route path="/operations" element={<OperationsDataPage />} />
          <Route path="/research" element={<ResearchPage />} />
          <Route element={<AdminRoute />}>
            <Route
              path="/evaluations"
              element={
                <Suspense fallback={<LoadingScreen message="Loading evaluation dashboard..." />}>
                  <EvaluationsPage />
                </Suspense>
              }
            />
            <Route
              path="/users"
              element={
                <Suspense fallback={<LoadingScreen message="Loading user management..." />}>
                  <UsersPage />
                </Suspense>
              }
            />
          </Route>
          <Route path="/profile" element={<ProfilePage />} />
        </Route>
      </Route>

      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  )
}

export function App() {
  return (
    <ToastProvider>
      <AuthProvider>
        <AppRoutes />
        <ToastContainer />
      </AuthProvider>
    </ToastProvider>
  )
}

export default App
