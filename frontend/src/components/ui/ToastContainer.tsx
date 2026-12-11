import { CheckCircle2, Info, X, AlertCircle } from 'lucide-react'
import { useToast, type ToastVariant } from '../../context/ToastContext'

const VARIANT_STYLES: Record<ToastVariant, string> = {
  success: 'border-emerald-200 bg-emerald-50 text-emerald-900',
  error: 'border-rose-200 bg-rose-50 text-rose-900',
  info: 'border-slate-200 bg-white text-slate-900',
}

function ToastIcon({ variant }: { variant: ToastVariant }) {
  if (variant === 'success') return <CheckCircle2 className="h-4 w-4 text-emerald-600 shrink-0" />
  if (variant === 'error') return <AlertCircle className="h-4 w-4 text-rose-600 shrink-0" />
  return <Info className="h-4 w-4 text-indigo-600 shrink-0" />
}

export function ToastContainer() {
  const { toasts, dismissToast } = useToast()

  if (toasts.length === 0) return null

  return (
    <div
      aria-live="polite"
      className="fixed right-4 bottom-4 z-50 flex w-full max-w-sm flex-col gap-2"
    >
      {toasts.map((toast) => (
        <div
          key={toast.id}
          role="status"
          className={`flex items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm shadow-md ${VARIANT_STYLES[toast.variant]}`}
        >
          <div className="flex items-center gap-2.5">
            <ToastIcon variant={toast.variant} />
            <span>{toast.message}</span>
          </div>
          <button
            type="button"
            onClick={() => dismissToast(toast.id)}
            aria-label="Dismiss notification"
            className="rounded p-1 opacity-60 hover:opacity-100"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      ))}
    </div>
  )
}
