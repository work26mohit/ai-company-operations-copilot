import { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  History,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  XCircle,
} from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { useAuth } from '../../hooks/useAuth'
import { approvalService } from '../../services/approvals/approvalService'
import type {
  ApprovalAuditLogRead,
  ApprovalRequestRead,
  ApprovalStatus,
} from '../../types/approval'
import { extractApiErrorMessage } from '../../utils/errors'

const STATUS_FILTERS: { label: string; value: string }[] = [
  { label: 'All', value: '' },
  { label: 'Pending', value: 'pending' },
  { label: 'Approved (Pending Exec)', value: 'approved' },
  { label: 'Executing', value: 'executing' },
  { label: 'Executed', value: 'executed' },
  { label: 'Rejected', value: 'rejected' },
  { label: 'Cancelled', value: 'cancelled' },
  { label: 'Expired', value: 'expired' },
  { label: 'Failed', value: 'failed' },
]

function approvalStatusBadge(status: ApprovalStatus): {
  label: string
  variant: 'emerald' | 'amber' | 'rose' | 'indigo' | 'slate'
} {
  switch (status) {
    case 'pending':
      return { label: 'Pending Approval', variant: 'amber' }
    case 'approved':
      return { label: 'Approved (Not Executed)', variant: 'indigo' }
    case 'executing':
      return { label: 'Executing...', variant: 'indigo' }
    case 'executed':
      return { label: 'Executed', variant: 'emerald' }
    case 'rejected':
      return { label: 'Rejected', variant: 'rose' }
    case 'cancelled':
      return { label: 'Cancelled', variant: 'slate' }
    case 'expired':
      return { label: 'Expired', variant: 'slate' }
    case 'failed':
      return { label: 'Execution Failed', variant: 'rose' }
  }
}

type ModalAction = 'approve' | 'reject' | 'cancel'

interface PendingDialogState {
  approval: ApprovalRequestRead
  action: ModalAction
}

export function ApprovalsPage() {
  const { user } = useAuth()
  const { showToast } = useToast()
  const isAdmin = user?.role === 'admin'

  const [approvals, setApprovals] = useState<ApprovalRequestRead[]>([])
  const [total, setTotal] = useState(0)
  const [statusFilter, setStatusFilter] = useState('')
  const [isLoading, setIsLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reconciliationNotice, setReconciliationNotice] = useState<string | null>(null)
  const [actionBusyId, setActionBusyId] = useState<string | null>(null)

  const [dialog, setDialog] = useState<PendingDialogState | null>(null)
  const [reasonText, setReasonText] = useState('')

  const [expandedAuditId, setExpandedAuditId] = useState<string | null>(null)
  const [auditLogsById, setAuditLogsById] = useState<Record<string, ApprovalAuditLogRead[]>>({})

  const loadApprovals = useCallback(async () => {
    setIsLoading(true)
    setLoadError(null)
    try {
      const res = await approvalService.listApprovals(statusFilter || undefined, 50)
      setApprovals(res.items)
      setTotal(res.total)
    } catch (err) {
      const msg = extractApiErrorMessage(err, 'Unable to load approval requests')
      setLoadError(msg)
    } finally {
      setIsLoading(false)
    }
  }, [statusFilter])

  useEffect(() => {
    void loadApprovals()
  }, [loadApprovals])

  const handleToggleAudit = async (approvalId: string) => {
    if (expandedAuditId === approvalId) {
      setExpandedAuditId(null)
      return
    }
    setExpandedAuditId(approvalId)
    try {
      const detail = await approvalService.getApprovalDetail(approvalId)
      setAuditLogsById((prev) => ({ ...prev, [approvalId]: detail.audit_logs }))
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to load audit logs'), 'error')
    }
  }

  const handleConfirmDialog = async () => {
    if (!dialog) return
    const target = dialog.approval
    setActionBusyId(target.id)
    try {
      const cleanReason = reasonText.trim() || undefined
      const res =
        dialog.action === 'approve'
          ? await approvalService.approveRequest(target.id, cleanReason)
          : dialog.action === 'reject'
            ? await approvalService.rejectRequest(target.id, cleanReason)
            : await approvalService.cancelRequest(target.id, cleanReason)

      if (res.execution_outcome === 'pending_reconciliation') {
        const notice =
          res.resumed_response ??
          'Decision was recorded, and execution is pending reconciliation. Do not submit a duplicate request; use Run Recovery or Refresh instead.'
        setReconciliationNotice(notice)
        showToast(notice, 'info')
      } else {
        setReconciliationNotice(null)
        showToast(
          res.resumed_response ?? `Approval ${res.approval.status}`,
          res.approval.status === 'failed' ? 'error' : 'success',
        )
      }
      setDialog(null)
      setReasonText('')
      await loadApprovals()
      if (expandedAuditId === target.id) {
        const detail = await approvalService.getApprovalDetail(target.id)
        setAuditLogsById((prev) => ({ ...prev, [target.id]: detail.audit_logs }))
      }
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Failed to process approval action'), 'error')
    } finally {
      setActionBusyId(null)
    }
  }

  const handleRecover = async (approvalId: string) => {
    setActionBusyId(approvalId)
    try {
      const res = await approvalService.recoverRequest(approvalId)
      showToast(res.resumed_response ?? `Recovered (${res.approval.status})`, 'info')
      await loadApprovals()
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Recovery action failed'), 'error')
    } finally {
      setActionBusyId(null)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Human Approvals</h1>
          <p className="mt-1 text-sm text-slate-600">
            {isAdmin
              ? 'Administrator review queue for approval-gated synthetic business mutations (separation of duties enforced).'
              : 'Track your proposed business actions waiting for administrator review or cancel pending requests.'}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant={isAdmin ? 'indigo' : 'emerald'}>
            {isAdmin ? 'Reviewer Queue (Admin)' : 'My Requests (Employee)'}
          </Badge>
          <Button variant="secondary" onClick={() => void loadApprovals()} disabled={isLoading}>
            <RefreshCw className={`h-4 w-4 ${isLoading ? 'animate-spin' : ''}`} />
            Refresh
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {STATUS_FILTERS.map((item) => (
          <button
            key={item.label}
            type="button"
            onClick={() => setStatusFilter(item.value)}
            className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
              statusFilter === item.value
                ? 'border-indigo-600 bg-indigo-600 text-white'
                : 'border-slate-200 bg-white text-slate-700 hover:border-indigo-300 hover:bg-indigo-50'
            }`}
          >
            {item.label}
          </button>
        ))}
        <span className="ml-auto text-xs text-slate-500">Total: {total}</span>
      </div>

      {reconciliationNotice && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Execution Pending Reconciliation</p>
            <p className="mt-0.5">{reconciliationNotice}</p>
          </div>
        </div>
      )}

      {loadError ? (
        <Card>
          <p role="alert" className="text-sm font-medium text-rose-600">
            {loadError}
          </p>
        </Card>
      ) : isLoading ? (
        <Card>
          <p className="text-sm text-slate-500">Loading approval requests...</p>
        </Card>
      ) : approvals.length === 0 ? (
        <Card>
          <div className="py-6 text-center text-sm text-slate-500">
            No approval requests match the selected filter.
          </div>
        </Card>
      ) : (
        <div className="space-y-4">
          {approvals.map((item) => {
            const st = approvalStatusBadge(item.status)
            const isOwnRequest = item.owner_user_id === user?.id
            const canAdminDecide = isAdmin && !isOwnRequest && item.status === 'pending'
            const canCancel = isOwnRequest && item.status === 'pending'
            const canRecover =
              isAdmin && (item.status === 'approved' || item.status === 'executing')
            const isBusy = actionBusyId === item.id
            const logs = auditLogsById[item.id] ?? []

            return (
              <Card key={item.id}>
                <div className="space-y-3">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={st.variant}>{st.label}</Badge>
                        <Badge variant={item.risk_level === 'high' ? 'rose' : 'amber'}>
                          Risk: {item.risk_level}
                        </Badge>
                        <span className="font-mono text-xs text-slate-600">{item.action_type}</span>
                      </div>
                      <h2 className="text-base font-semibold text-slate-900">
                        {item.action_summary}
                      </h2>
                      <p className="text-xs text-slate-500">
                        ID: <span className="font-mono">{item.id}</span>
                        {item.requester_email ? ` • Requester: ${item.requester_email}` : ''}
                        {' • '}Expires: {new Date(item.expires_at).toLocaleString()}
                      </p>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {canAdminDecide && (
                        <>
                          <Button
                            type="button"
                            disabled={isBusy}
                            onClick={() => {
                              setDialog({ approval: item, action: 'approve' })
                              setReasonText('')
                            }}
                          >
                            <CheckCircle2 className="h-4 w-4" />
                            Approve
                          </Button>
                          <Button
                            type="button"
                            variant="danger"
                            disabled={isBusy}
                            onClick={() => {
                              setDialog({ approval: item, action: 'reject' })
                              setReasonText('')
                            }}
                          >
                            <XCircle className="h-4 w-4" />
                            Reject
                          </Button>
                        </>
                      )}

                      {isAdmin && isOwnRequest && item.status === 'pending' && (
                        <span className="rounded bg-amber-50 px-2 py-1 text-xs font-medium text-amber-800">
                          Self-approval blocked
                        </span>
                      )}

                      {canCancel && (
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={isBusy}
                          onClick={() => {
                            setDialog({ approval: item, action: 'cancel' })
                            setReasonText('')
                          }}
                        >
                          Cancel Request
                        </Button>
                      )}

                      {canRecover && (
                        <Button
                          type="button"
                          variant="secondary"
                          disabled={isBusy}
                          isLoading={isBusy}
                          onClick={() => void handleRecover(item.id)}
                        >
                          <RotateCcw className="h-4 w-4" />
                          Recover Execution
                        </Button>
                      )}

                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => void handleToggleAudit(item.id)}
                      >
                        <History className="h-4 w-4" />
                        Audit Trail
                      </Button>
                    </div>
                  </div>

                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                    <p className="font-semibold text-slate-700">Validated Action Payload</p>
                    <pre className="mt-1 overflow-x-auto font-mono text-[11px] text-slate-700">
                      {JSON.stringify(item.action_payload, null, 2)}
                    </pre>
                  </div>

                  {item.execution_result_summary && (
                    <div className="flex items-start gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-900">
                      <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                      <div>
                        <p className="font-semibold">Created Business Record Summary</p>
                        <p className="mt-0.5 font-mono">
                          {JSON.stringify(item.execution_result_summary)}
                        </p>
                      </div>
                    </div>
                  )}

                  {item.safe_error_message && (
                    <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
                      <span>{item.safe_error_message}</span>
                    </div>
                  )}

                  {item.decision_reason && (
                    <p className="text-xs text-slate-600">
                      <span className="font-semibold">Decision Reason:</span>{' '}
                      {item.decision_reason}
                      {item.decided_by_email ? ` (by ${item.decided_by_email})` : ''}
                    </p>
                  )}

                  {expandedAuditId === item.id && (
                    <div className="rounded-lg border border-slate-200 bg-white p-3 text-xs">
                      <p className="mb-2 font-semibold text-slate-700">Chronological Audit Log</p>
                      {logs.length === 0 ? (
                        <p className="text-slate-500">Loading audit events...</p>
                      ) : (
                        <ul className="space-y-1.5">
                          {logs.map((ev) => (
                            <li
                              key={ev.id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded bg-slate-50 px-2.5 py-1.5"
                            >
                              <div className="flex items-center gap-2">
                                <Badge variant="slate">{ev.event_type}</Badge>
                                <span className="text-slate-700">
                                  {ev.previous_status ? `${ev.previous_status} -> ` : ''}
                                  <span className="font-semibold">{ev.new_status}</span>
                                </span>
                              </div>
                              <span className="flex items-center gap-1 text-slate-500">
                                <Clock className="h-3 w-3" />
                                {new Date(ev.created_at).toLocaleString()}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}

      {dialog && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="approval-confirm-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
        >
          <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-5 shadow-xl">
            <h2 id="approval-confirm-title" className="text-lg font-semibold text-slate-900">
              {dialog.action === 'approve'
                ? 'Confirm Approve Action'
                : dialog.action === 'reject'
                  ? 'Confirm Reject Action'
                  : 'Confirm Cancel Request'}
            </h2>
            <p className="mt-2 text-sm text-slate-600">{dialog.approval.action_summary}</p>
            {dialog.action === 'approve' && (
              <p className="mt-1.5 text-xs font-medium text-amber-800">
                Approving resumes the LangGraph checkpoint and atomically writes the synthetic
                business record.
              </p>
            )}
            <div className="mt-4">
              <label htmlFor="approval-reason" className="block text-xs font-medium text-slate-700">
                Decision Reason (optional)
              </label>
              <textarea
                id="approval-reason"
                rows={3}
                value={reasonText}
                onChange={(e) => setReasonText(e.target.value)}
                placeholder="Enter justification or note for the audit trail..."
                className="mt-1 block w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200"
              />
            </div>
            <div className="mt-5 flex justify-end gap-2">
              <Button
                type="button"
                variant="secondary"
                disabled={actionBusyId === dialog.approval.id}
                onClick={() => setDialog(null)}
              >
                Back
              </Button>
              <Button
                type="button"
                variant={dialog.action === 'reject' ? 'danger' : 'primary'}
                isLoading={actionBusyId === dialog.approval.id}
                onClick={() => void handleConfirmDialog()}
              >
                {dialog.action === 'approve'
                  ? 'Confirm & Execute'
                  : dialog.action === 'reject'
                    ? 'Confirm Reject'
                    : 'Confirm Cancel'}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
