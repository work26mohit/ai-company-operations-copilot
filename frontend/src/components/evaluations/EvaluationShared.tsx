import { useEffect, useState, type ReactNode } from 'react'
import { AlertCircle, Check, Copy, HelpCircle, RefreshCw } from 'lucide-react'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import type { EvalRunStatus } from '../../types/evaluation'

export function MetricHelp({ text, label }: { text: string; label: string }) {
  const [open, setOpen] = useState(false)
  return (
    <span className="relative inline-flex items-center">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        onBlur={() => setOpen(false)}
        aria-label={`Explain ${label}`}
        title={text}
        className="ml-1 inline-flex rounded-full p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
      >
        <HelpCircle className="h-3.5 w-3.5" />
      </button>
      {open && (
        <span
          role="tooltip"
          className="absolute left-0 top-6 z-30 w-64 rounded-lg border border-slate-200 bg-slate-900 p-2.5 text-xs font-normal leading-relaxed text-white shadow-lg"
        >
          {text}
        </span>
      )}
    </span>
  )
}

export function StatCard({
  label,
  value,
  helper,
  tooltip,
  badge,
  tone = 'default',
}: {
  label: string
  value: string | number
  helper?: string
  tooltip?: string
  badge?: ReactNode
  tone?: 'default' | 'emerald' | 'amber' | 'rose' | 'indigo'
}) {
  const valueClass =
    tone === 'emerald'
      ? 'text-emerald-700'
      : tone === 'amber'
        ? 'text-amber-700'
        : tone === 'rose'
          ? 'text-rose-700'
          : tone === 'indigo'
            ? 'text-indigo-700'
            : 'text-slate-900'

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
      <div className="flex items-start justify-between gap-2">
        <p className="flex items-center text-xs font-medium uppercase tracking-wide text-slate-500">
          <span>{label}</span>
          {tooltip && <MetricHelp text={tooltip} label={label} />}
        </p>
        {badge}
      </div>
      <p className={`mt-2 text-2xl font-bold tracking-tight ${valueClass}`}>{value}</p>
      {helper && <p className="mt-1 text-xs text-slate-500">{helper}</p>}
    </div>
  )
}

export function EvalRunStatusBadge({ status }: { status: EvalRunStatus | string }) {
  switch (status) {
    case 'completed':
      return <Badge variant="emerald">Completed</Badge>
    case 'threshold_failed':
      return <Badge variant="amber">Threshold Failed</Badge>
    case 'failed':
      return <Badge variant="rose">Failed</Badge>
    case 'cancelled':
      return <Badge variant="slate">Cancelled</Badge>
    case 'running':
      return <Badge variant="indigo">Running</Badge>
    case 'pending':
      return <Badge variant="amber">Pending</Badge>
    default:
      return <Badge variant="slate">{status}</Badge>
  }
}

export function MetricTierBadge({ tier }: { tier: string }) {
  switch (tier) {
    case 'deterministic':
      return <Badge variant="indigo">Deterministic</Badge>
    case 'heuristic':
      return <Badge variant="amber">Heuristic</Badge>
    case 'llm_judge':
      return <Badge variant="slate">LLM Judge</Badge>
    default:
      return <Badge variant="slate">{tier}</Badge>
  }
}

export function MetricStatusBadge({ status }: { status: string }) {
  switch (status) {
    case 'evaluated':
      return <Badge variant="emerald">Evaluated</Badge>
    case 'skipped':
      return <Badge variant="slate">Skipped</Badge>
    case 'not_applicable':
      return <Badge variant="slate">Not Applicable</Badge>
    case 'unknown':
      return <Badge variant="amber">Unknown</Badge>
    case 'error':
      return <Badge variant="rose">Error</Badge>
    default:
      return <Badge variant="slate">{status}</Badge>
  }
}

export function HorizontalBarList({
  items,
  maxOverride,
  emptyMessage = 'No data available for the selected window.',
  barColorClass = 'bg-indigo-600',
}: {
  items: { label: string; value: number; formattedValue?: string; sublabel?: string }[]
  maxOverride?: number
  emptyMessage?: string
  barColorClass?: string
}) {
  if (items.length === 0) {
    return <p className="text-sm text-slate-500">{emptyMessage}</p>
  }
  const computedMax =
    maxOverride !== undefined && maxOverride > 0
      ? maxOverride
      : Math.max(...items.map((item) => item.value), 1)

  return (
    <div className="space-y-3" role="list">
      {items.map((item) => {
        const pct = Math.max(0, Math.min(100, (item.value / computedMax) * 100))
        return (
          <div key={item.label} role="listitem" className="space-y-1">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="truncate font-medium text-slate-700" title={item.label}>
                {item.label}
              </span>
              <span className="shrink-0 font-mono text-slate-600">
                {item.formattedValue ?? item.value.toLocaleString()}
              </span>
            </div>
            <div
              className="h-2 w-full overflow-hidden rounded-full bg-slate-100"
              aria-label={`${item.label}: ${item.formattedValue ?? item.value}`}
            >
              <div
                className={`h-full rounded-full ${barColorClass}`}
                style={{ width: `${pct}%` }}
              />
            </div>
            {item.sublabel && <p className="text-[11px] text-slate-500">{item.sublabel}</p>}
          </div>
        )
      })}
    </div>
  )
}

export function LoadingSkeletonGrid({ count = 4 }: { count?: number }) {
  return (
    <div
      aria-busy="true"
      aria-label="Loading analytics data"
      className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"
    >
      {Array.from({ length: count }).map((_, idx) => (
        <div
          key={idx}
          className="h-28 animate-pulse rounded-xl border border-slate-200 bg-slate-100/80 p-4"
        />
      ))}
    </div>
  )
}

export function ErrorBanner({
  message,
  onRetry,
}: {
  message: string
  onRetry?: () => void
}) {
  return (
    <div
      role="alert"
      className="flex flex-col justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800 sm:flex-row sm:items-center"
    >
      <div className="flex items-start gap-2.5">
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
        <span>{message}</span>
      </div>
      {onRetry && (
        <Button type="button" variant="secondary" onClick={onRetry} className="shrink-0 py-1.5 text-xs">
          <RefreshCw className="h-3.5 w-3.5" />
          Retry
        </Button>
      )}
    </div>
  )
}

export function EmptyStateBox({
  title,
  description,
  action,
}: {
  title: string
  description: string
  action?: ReactNode
}) {
  return (
    <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50/70 p-8 text-center">
      <h3 className="text-sm font-semibold text-slate-800">{title}</h3>
      <p className="mx-auto mt-1 max-w-xl text-xs leading-relaxed text-slate-500">{description}</p>
      {action && <div className="mt-4 flex justify-center">{action}</div>}
    </div>
  )
}

export function CopyIdButton({ value, label }: { value: string | null | undefined; label: string }) {
  const [copied, setCopied] = useState(false)
  if (!value) {
    return <span className="text-xs text-slate-400">—</span>
  }

  const handleCopy = async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(value)
        setCopied(true)
        setTimeout(() => setCopied(false), 1500)
      }
    } catch {
      setCopied(false)
    }
  }

  return (
    <span className="inline-flex items-center gap-1.5 font-mono text-xs text-slate-700">
      <span className="max-w-[160px] truncate" title={value}>
        {value}
      </span>
      <button
        type="button"
        onClick={() => void handleCopy()}
        aria-label={`Copy ${label}`}
        title={`Copy ${label}`}
        className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500"
      >
        {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
      </button>
    </span>
  )
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel = 'Confirm',
  cancelLabel = 'Keep Running',
  confirmVariant = 'danger',
  isBusy = false,
  onConfirm,
  onCancel,
}: {
  open: boolean
  title: string
  description: string
  confirmLabel?: string
  cancelLabel?: string
  confirmVariant?: 'danger' | 'primary'
  isBusy?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  useEffect(() => {
    if (!open) return
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape' && !isBusy) {
        onCancel()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, isBusy, onCancel])

  if (!open) return null

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4"
    >
      <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-6 shadow-xl">
        <h3 id="confirm-dialog-title" className="text-base font-semibold text-slate-900">
          {title}
        </h3>
        <p className="mt-2 text-sm text-slate-600">{description}</p>
        <div className="mt-5 flex justify-end gap-2.5">
          <Button type="button" variant="secondary" disabled={isBusy} onClick={onCancel}>
            {cancelLabel}
          </Button>
          <Button
            type="button"
            variant={confirmVariant}
            isLoading={isBusy}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </div>
      </div>
    </div>
  )
}
