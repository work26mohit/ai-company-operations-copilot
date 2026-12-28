import { useCallback, useEffect, useState } from 'react'
import {
  KeyRound,
  RefreshCw,
  Search,
  UserCheck,
  UserPlus,
  UserX,
  Users as UsersIcon,
} from 'lucide-react'
import {
  EmployeeCreateModal,
  ResetPasswordModal,
  StatusConfirmModal,
} from '../../components/users/EmployeeModals'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'
import { adminUserService } from '../../services/users/adminUserService'
import type { User } from '../../types/auth'
import { extractApiErrorMessage } from '../../utils/errors'

const PAGE_SIZE = 10

export function UsersPage() {
  const { user: currentUser } = useAuth()
  const { showToast } = useToast()

  const [users, setUsers] = useState<User[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(0)
  const [searchInput, setSearchInput] = useState('')
  const [appliedSearch, setAppliedSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'active' | 'inactive'>('all')

  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const [showCreateModal, setShowCreateModal] = useState(false)
  const [resetTarget, setResetTarget] = useState<User | null>(null)
  const [statusTarget, setStatusTarget] = useState<{ user: User; nextActive: boolean } | null>(null)

  const loadUsers = useCallback(async () => {
    setIsLoading(true)
    setError(null)
    try {
      const response = await adminUserService.listUsers({
        search: appliedSearch,
        status: statusFilter,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      })
      setUsers(response.items)
      setTotal(response.total)
    } catch (err) {
      setError(extractApiErrorMessage(err, 'Unable to load workspace users'))
    } finally {
      setIsLoading(false)
    }
  }, [appliedSearch, statusFilter, page])

  useEffect(() => {
    void loadUsers()
  }, [loadUsers])

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))

  const handleApplySearch = () => {
    setPage(0)
    setAppliedSearch(searchInput.trim())
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">User Management</h1>
          <p className="mt-1 text-sm text-slate-600">
            Provision employee accounts, manage access status, and issue temporary password resets.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            isLoading={isLoading}
            onClick={() => void loadUsers()}
          >
            <RefreshCw className="h-4 w-4" />
            <span>Refresh</span>
          </Button>
          <Button type="button" onClick={() => setShowCreateModal(true)}>
            <UserPlus className="h-4 w-4" />
            <span>Add Employee</span>
          </Button>
        </div>
      </div>

      <Card>
        <div className="flex flex-col gap-3 border-b border-slate-100 pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex flex-1 flex-wrap items-center gap-2">
            <div className="relative min-w-[220px] flex-1 sm:max-w-xs">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input
                type="search"
                aria-label="Search users by name or email"
                placeholder="Search name or email..."
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault()
                    handleApplySearch()
                  }
                }}
                className="block w-full rounded-lg border border-slate-300 bg-white py-2 pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200"
              />
            </div>

            <select
              aria-label="Filter by account status"
              value={statusFilter}
              onChange={(e) => {
                setPage(0)
                setStatusFilter(e.target.value as 'all' | 'active' | 'inactive')
              }}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-700 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200"
            >
              <option value="all">All statuses</option>
              <option value="active">Active only</option>
              <option value="inactive">Inactive only</option>
            </select>

            <Button type="button" variant="secondary" onClick={handleApplySearch}>
              Apply
            </Button>
          </div>

          <p className="text-xs font-medium text-slate-500">
            Showing {users.length} of {total} accounts
          </p>
        </div>

        {error && (
          <div
            role="alert"
            className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700"
          >
            <span>{error}</span>
            <Button type="button" variant="secondary" onClick={() => void loadUsers()}>
              Retry
            </Button>
          </div>
        )}

        {isLoading ? (
          <div className="mt-4 space-y-3" aria-label="Loading users">
            {[1, 2, 3].map((row) => (
              <div key={row} className="h-12 animate-pulse rounded-lg bg-slate-100" />
            ))}
          </div>
        ) : users.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-12 text-center">
            <UsersIcon className="h-8 w-8 text-slate-300" />
            <p className="mt-2 text-sm font-medium text-slate-700">No matching accounts found</p>
            <p className="mt-1 text-xs text-slate-500">
              Try adjusting your search query or account status filter.
            </p>
          </div>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  <th className="py-3 pr-4">Full Name</th>
                  <th className="py-3 pr-4">Email</th>
                  <th className="py-3 pr-4">Role</th>
                  <th className="py-3 pr-4">Status</th>
                  <th className="py-3 pr-4">Password State</th>
                  <th className="py-3 pr-4">Created</th>
                  <th className="py-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {users.map((item) => {
                  const isProtectedAdmin = item.role === 'admin' || item.id === currentUser?.id
                  return (
                    <tr key={item.id} className="hover:bg-slate-50/70">
                      <td className="py-3.5 pr-4 font-medium text-slate-900">{item.full_name}</td>
                      <td className="py-3.5 pr-4 text-slate-600">{item.email}</td>
                      <td className="py-3.5 pr-4">
                        <Badge variant={item.role === 'admin' ? 'indigo' : 'slate'}>
                          {item.role}
                        </Badge>
                      </td>
                      <td className="py-3.5 pr-4">
                        <Badge variant={item.is_active ? 'emerald' : 'rose'}>
                          {item.is_active ? 'Active' : 'Inactive'}
                        </Badge>
                      </td>
                      <td className="py-3.5 pr-4">
                        {item.must_change_password ? (
                          <Badge variant="amber">Change Required</Badge>
                        ) : (
                          <Badge variant="slate">Standard</Badge>
                        )}
                      </td>
                      <td className="py-3.5 pr-4 text-xs text-slate-500">
                        {new Date(item.created_at).toLocaleDateString()}
                      </td>
                      <td className="py-3.5 text-right">
                        {isProtectedAdmin ? (
                          <span className="text-xs font-medium text-slate-400">
                            Protected (Admin)
                          </span>
                        ) : (
                          <div className="inline-flex flex-wrap justify-end gap-2">
                            <Button
                              type="button"
                              variant="secondary"
                              onClick={() => setResetTarget(item)}
                              aria-label={`Reset password for ${item.email}`}
                            >
                              <KeyRound className="h-3.5 w-3.5" />
                              <span>Reset Password</span>
                            </Button>
                            {item.is_active ? (
                              <Button
                                type="button"
                                variant="danger"
                                onClick={() =>
                                  setStatusTarget({ user: item, nextActive: false })
                                }
                                aria-label={`Deactivate ${item.email}`}
                              >
                                <UserX className="h-3.5 w-3.5" />
                                <span>Deactivate</span>
                              </Button>
                            ) : (
                              <Button
                                type="button"
                                variant="secondary"
                                onClick={() =>
                                  setStatusTarget({ user: item, nextActive: true })
                                }
                                aria-label={`Activate ${item.email}`}
                              >
                                <UserCheck className="h-3.5 w-3.5" />
                                <span>Activate</span>
                              </Button>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {total > PAGE_SIZE && (
          <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-4 text-xs text-slate-600">
            <span>
              Page {page + 1} of {totalPages}
            </span>
            <div className="flex gap-2">
              <Button
                type="button"
                variant="secondary"
                disabled={page === 0 || isLoading}
                onClick={() => setPage((p) => Math.max(0, p - 1))}
              >
                Previous
              </Button>
              <Button
                type="button"
                variant="secondary"
                disabled={page + 1 >= totalPages || isLoading}
                onClick={() => setPage((p) => p + 1)}
              >
                Next
              </Button>
            </div>
          </div>
        )}
      </Card>

      {showCreateModal && (
        <EmployeeCreateModal
          onClose={() => setShowCreateModal(false)}
          onCreated={(created) => {
            setShowCreateModal(false)
            showToast(`Employee account created for ${created.email}`, 'success')
            void loadUsers()
          }}
        />
      )}

      {resetTarget && (
        <ResetPasswordModal
          targetUser={resetTarget}
          onClose={() => setResetTarget(null)}
          onResetComplete={(updated) => {
            setResetTarget(null)
            showToast(`Temporary password issued for ${updated.email}`, 'success')
            void loadUsers()
          }}
        />
      )}

      {statusTarget && (
        <StatusConfirmModal
          targetUser={statusTarget.user}
          nextActive={statusTarget.nextActive}
          onClose={() => setStatusTarget(null)}
          onConfirmed={(updated) => {
            setStatusTarget(null)
            showToast(
              updated.is_active
                ? `Activated ${updated.email}`
                : `Deactivated ${updated.email} and revoked active sessions`,
              'success',
            )
            void loadUsers()
          }}
        />
      )}
    </div>
  )
}

export default UsersPage
