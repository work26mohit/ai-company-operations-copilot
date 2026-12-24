import { useEffect, useState } from 'react'
import { CheckCircle2, Lock, Server, ShieldAlert, Users } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Card } from '../../components/ui/Card'
import { useAuth } from '../../hooks/useAuth'
import { authService } from '../../services/auth/authService'
import { securityService } from '../../services/security/securityService'
import type { HealthResponse, ReadinessResponse, User } from '../../types/auth'
import type { SecuritySummaryResponse } from '../../types/security'
import { extractApiErrorMessage } from '../../utils/errors'

const ROADMAP_MODULES = [
  { name: 'Knowledge Base & Hybrid Retrieval', phase: 'Phase 2', status: 'Active' },
  { name: 'LiteLLM & LangGraph Orchestrator', phase: 'Phase 3', status: 'Active' },
  { name: 'Knowledge Assistant', phase: 'Phase 4', status: 'Active' },
  { name: 'Operations Agent (Read-Only + Approval-Gated Writes)', phase: 'Phase 5 / 6', status: 'Active' },
  { name: 'Persistent Conversations, Checkpoints & Human Approvals', phase: 'Phase 6', status: 'Active' },
  { name: 'Multi-Step Research Agent & Web Search', phase: 'Phase 7', status: 'Active' },
  { name: 'Security, AI Guardrails & Runtime Reliability', phase: 'Phase 8', status: 'Active' },
  { name: 'Evaluation, Observability & AI Quality Monitoring', phase: 'Phase 9', status: 'Active' },
]

export function DashboardPage() {
  const { user } = useAuth()
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [readiness, setReadiness] = useState<ReadinessResponse | null>(null)
  const [healthError, setHealthError] = useState<string | null>(null)
  const [users, setUsers] = useState<User[]>([])
  const [usersError, setUsersError] = useState<string | null>(null)
  const [securitySummary, setSecuritySummary] = useState<SecuritySummaryResponse | null>(null)
  const [securityError, setSecurityError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(true)

  useEffect(() => {
    let active = true
    const loadDashboard = async () => {
      setIsLoading(true)
      try {
        const [healthResult, readinessResult] = await Promise.all([
          authService.getHealth(),
          securityService.getReadiness().catch(() => null),
        ])
        if (active) {
          setHealth(healthResult)
          setReadiness(readinessResult)
          setHealthError(null)
        }
      } catch (err) {
        if (active) {
          setHealthError(extractApiErrorMessage(err, 'Unable to reach backend health endpoint'))
        }
      }

      if (user?.role === 'admin') {
        try {
          const [directory, summary] = await Promise.all([
            authService.listUsers(),
            securityService.getSecuritySummary(8).catch((secErr) => {
              if (active) {
                setSecurityError(extractApiErrorMessage(secErr, 'Unable to load security summary'))
              }
              return null
            }),
          ])
          if (active) {
            setUsers(directory.items)
            setUsersError(null)
            if (summary) {
              setSecuritySummary(summary)
              setSecurityError(null)
            }
          }
        } catch (err) {
          if (active) {
            setUsersError(extractApiErrorMessage(err, 'Unable to load directory'))
          }
        }
      }
      if (active) {
        setIsLoading(false)
      }
    }

    void loadDashboard()
    return () => {
      active = false
    }
  }, [user?.role])

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Operations Overview</h1>
          <p className="mt-1 text-sm text-slate-600">
            Signed in as <span className="font-medium text-slate-900">{user?.full_name}</span>
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant={user?.role === 'admin' ? 'indigo' : 'emerald'}>
            Role: {user?.role}
          </Badge>
          <Badge variant="slate">Phase 9 Active</Badge>
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <div className="flex items-center gap-3">
            <div className="rounded-lg bg-indigo-50 p-2.5 text-indigo-600">
              <CheckCircle2 className="h-5 w-5" />
            </div>
            <div>
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
                Session Status
              </p>
              <p className="mt-0.5 text-lg font-semibold text-slate-900">Authenticated</p>
            </div>
          </div>
        </Card>

        <Card>
          <div className="flex items-center gap-3">
            <div className="rounded-lg bg-emerald-50 p-2.5 text-emerald-600">
              <Server className="h-5 w-5" />
            </div>
            <div>
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
                Platform Health
              </p>
              <p className="mt-0.5 text-lg font-semibold text-slate-900 capitalize">
                {isLoading ? 'Checking...' : health?.status ?? 'Unavailable'}
              </p>
            </div>
          </div>
        </Card>

        <Card>
          <div className="flex items-center gap-3">
            <div className="rounded-lg bg-slate-100 p-2.5 text-slate-700">
              <Lock className="h-5 w-5" />
            </div>
            <div>
              <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
                Access Scope
              </p>
              <p className="mt-0.5 text-lg font-semibold text-slate-900 capitalize">
                {user?.role === 'admin' ? 'Administrator' : 'Employee'}
              </p>
            </div>
          </div>
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card
          title="Infrastructure Dependencies"
          description="Live status reported by GET /api/v1/health"
        >
          {healthError ? (
            <p role="alert" className="text-sm text-rose-600">
              {healthError}
            </p>
          ) : isLoading ? (
            <p className="text-sm text-slate-500">Checking PostgreSQL and Redis status...</p>
          ) : (
            <dl className="divide-y divide-slate-100 text-sm">
              <div className="flex items-center justify-between py-2.5">
                <dt className="font-medium text-slate-600">Environment</dt>
                <dd className="font-mono text-slate-900">{health?.environment}</dd>
              </div>
              <div className="flex items-center justify-between py-2.5">
                <dt className="font-medium text-slate-600">PostgreSQL Database</dt>
                <dd>
                  <Badge variant={health?.dependencies.database === 'ok' ? 'emerald' : 'rose'}>
                    {health?.dependencies.database}
                  </Badge>
                </dd>
              </div>
              <div className="flex items-center justify-between py-2.5">
                <dt className="font-medium text-slate-600">Redis Store</dt>
                <dd>
                  <Badge variant={health?.dependencies.redis === 'ok' ? 'emerald' : 'rose'}>
                    {health?.dependencies.redis}
                  </Badge>
                </dd>
              </div>
              {readiness && (
                <div className="flex items-center justify-between py-2.5">
                  <dt className="font-medium text-slate-600">AI Runtime Readiness</dt>
                  <dd>
                    <Badge
                      variant={
                        readiness.status === 'ready'
                          ? 'emerald'
                          : readiness.status === 'unavailable'
                            ? 'rose'
                            : 'amber'
                      }
                    >
                      {readiness.status}
                    </Badge>
                  </dd>
                </div>
              )}
            </dl>
          )}
        </Card>

        <Card
          title="Platform Capabilities Roadmap"
          description="Disabled navigation sections activate as upcoming phases are delivered."
        >
          <ul className="divide-y divide-slate-100 text-sm">
            {ROADMAP_MODULES.map((item) => (
              <li key={item.name} className="flex items-center justify-between py-2.5">
                <span className="text-slate-700">{item.name}</span>
                <div className="flex items-center gap-2">
                  <Badge variant={item.status === 'Active' ? 'emerald' : 'slate'}>
                    {item.status}
                  </Badge>
                  <Badge variant="slate">{item.phase}</Badge>
                </div>
              </li>
            ))}
          </ul>
        </Card>
      </div>

      {user?.role === 'admin' && (
        <Card
          title="Security Overview (Admin Only)"
          description="Sanitized 24-hour guardrail, rate-limit, and runtime reliability telemetry via GET /api/v1/security/summary."
          action={
            <div className="flex items-center gap-1.5 text-xs font-medium text-indigo-700">
              <ShieldAlert className="h-4 w-4" />
              <span>AI Runtime: {securitySummary?.ai_runtime_status ?? readiness?.status ?? 'ready'}</span>
            </div>
          }
        >
          {securityError ? (
            <p role="alert" className="text-sm text-rose-600">
              {securityError}
            </p>
          ) : !securitySummary ? (
            <p className="text-sm text-slate-500">Loading security overview...</p>
          ) : (
            <div className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-3">
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
                  <p className="text-[11px] font-medium uppercase text-slate-500">Security Events (24h)</p>
                  <p className="mt-0.5 text-lg font-semibold text-slate-900">
                    {securitySummary.total_events_24h}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
                  <p className="text-[11px] font-medium uppercase text-slate-500">Blocked Requests (24h)</p>
                  <p className="mt-0.5 text-lg font-semibold text-rose-700">
                    {securitySummary.blocked_requests_24h}
                  </p>
                </div>
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
                  <p className="text-[11px] font-medium uppercase text-slate-500">Rate Limit Hits (24h)</p>
                  <p className="mt-0.5 text-lg font-semibold text-amber-700">
                    {securitySummary.rate_limit_events_24h}
                  </p>
                </div>
              </div>

              {securitySummary.recent_events.length === 0 ? (
                <p className="text-xs text-slate-500">
                  No recent security blocks or redactions recorded in the last 24 hours.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-slate-200 text-[11px] uppercase text-slate-500">
                      <tr>
                        <th className="py-1.5 pr-3">Category</th>
                        <th className="py-1.5 pr-3">Severity</th>
                        <th className="py-1.5 pr-3">Reason</th>
                        <th className="py-1.5 pr-3">Outcome</th>
                        <th className="py-1.5">Time</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {securitySummary.recent_events.map((ev) => (
                        <tr key={ev.event_id}>
                          <td className="py-2 pr-3 font-medium text-slate-800">{ev.event_category}</td>
                          <td className="py-2 pr-3">
                            <Badge
                              variant={
                                ev.severity === 'critical' || ev.severity === 'high'
                                  ? 'rose'
                                  : ev.severity === 'medium'
                                    ? 'amber'
                                    : 'slate'
                              }
                            >
                              {ev.severity}
                            </Badge>
                          </td>
                          <td className="py-2 pr-3 font-mono text-slate-600">{ev.reason_code}</td>
                          <td className="py-2 pr-3 text-slate-700">{ev.action_outcome}</td>
                          <td className="py-2 text-slate-500">
                            {new Date(ev.created_at).toLocaleString()}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </Card>
      )}

      {user?.role === 'admin' && (
        <Card
          title="Workspace Directory (Admin Only)"
          description="Visible exclusively to administrator accounts via RBAC-protected GET /api/v1/users."
          action={
            <div className="flex items-center gap-1.5 text-xs font-medium text-indigo-700">
              <Users className="h-4 w-4" />
              <span>{users.length} users</span>
            </div>
          }
        >
          {usersError ? (
            <p role="alert" className="text-sm text-rose-600">
              {usersError}
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-slate-200 text-xs uppercase text-slate-500">
                  <tr>
                    <th className="py-2 pr-4">Name</th>
                    <th className="py-2 pr-4">Email</th>
                    <th className="py-2 pr-4">Role</th>
                    <th className="py-2">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {users.map((entry) => (
                    <tr key={entry.id}>
                      <td className="py-2.5 pr-4 font-medium text-slate-900">{entry.full_name}</td>
                      <td className="py-2.5 pr-4 text-slate-600">{entry.email}</td>
                      <td className="py-2.5 pr-4">
                        <Badge variant={entry.role === 'admin' ? 'indigo' : 'slate'}>
                          {entry.role}
                        </Badge>
                      </td>
                      <td className="py-2.5">
                        <Badge variant={entry.is_active ? 'emerald' : 'rose'}>
                          {entry.is_active ? 'Active' : 'Inactive'}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
    </div>
  )
}
