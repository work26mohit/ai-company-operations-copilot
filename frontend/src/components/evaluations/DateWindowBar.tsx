import { useState } from 'react'
import { Calendar, RefreshCw } from 'lucide-react'
import { Button } from '../ui/Button'
import {
  computePresetDateRange,
  formatLocalDateTime,
  validateDateRange,
  type DatePresetKey,
  type DateRangeSelection,
} from '../../utils/evaluationFormat'

const PRESET_LABELS: { key: Exclude<DatePresetKey, 'custom'>; label: string }[] = [
  { key: '7d', label: 'Last 7 days' },
  { key: '30d', label: 'Last 30 days' },
  { key: '90d', label: 'Last 90 days' },
]

export function DateWindowBar({
  selection,
  onChange,
  onRefresh,
  isLoading,
  lastRefreshedAt,
}: {
  selection: DateRangeSelection
  onChange: (next: DateRangeSelection) => void
  onRefresh: () => void
  isLoading: boolean
  lastRefreshedAt: string | null
}) {
  const [customStart, setCustomStart] = useState(selection.startDate)
  const [customEnd, setCustomEnd] = useState(selection.endDate)
  const [validationError, setValidationError] = useState<string | null>(null)
  const [showCustom, setShowCustom] = useState(selection.preset === 'custom')

  const handlePresetClick = (preset: Exclude<DatePresetKey, 'custom'>) => {
    const next = computePresetDateRange(preset)
    setCustomStart(next.startDate)
    setCustomEnd(next.endDate)
    setValidationError(null)
    setShowCustom(false)
    onChange(next)
  }

  const handleApplyCustom = () => {
    const err = validateDateRange(customStart, customEnd)
    if (err) {
      setValidationError(err)
      return
    }
    setValidationError(null)
    onChange({ preset: 'custom', startDate: customStart, endDate: customEnd })
  }

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-600">
            <Calendar className="h-3.5 w-3.5 text-slate-400" />
            Reporting Window (UTC):
          </span>
          {PRESET_LABELS.map((item) => {
            const active = selection.preset === item.key && !showCustom
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => handlePresetClick(item.key)}
                className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                  active
                    ? 'bg-indigo-600 text-white'
                    : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
                }`}
              >
                {item.label}
              </button>
            )
          })}
          <button
            type="button"
            onClick={() => setShowCustom((v) => !v)}
            className={`rounded-lg px-2.5 py-1 text-xs font-medium transition ${
              showCustom || selection.preset === 'custom'
                ? 'bg-indigo-600 text-white'
                : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
            }`}
          >
            Custom range
          </button>
          <span className="rounded-md bg-slate-50 px-2 py-1 font-mono text-[11px] text-slate-600 ring-1 ring-slate-200">
            {selection.startDate} .. {selection.endDate} UTC
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {lastRefreshedAt && (
            <span className="text-xs text-slate-500">
              Last refreshed: {formatLocalDateTime(lastRefreshedAt)}
            </span>
          )}
          <Button
            type="button"
            variant="secondary"
            isLoading={isLoading}
            onClick={onRefresh}
            className="py-1.5 text-xs"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
        </div>
      </div>

      {showCustom && (
        <div className="mt-3 flex flex-wrap items-end gap-3 border-t border-slate-100 pt-3">
          <div>
            <label htmlFor="eval-window-start" className="block text-xs font-medium text-slate-600">
              Start date (UTC)
            </label>
            <input
              id="eval-window-start"
              type="date"
              value={customStart}
              onChange={(e) => setCustomStart(e.target.value)}
              className="mt-1 rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
            />
          </div>
          <div>
            <label htmlFor="eval-window-end" className="block text-xs font-medium text-slate-600">
              End date (UTC)
            </label>
            <input
              id="eval-window-end"
              type="date"
              value={customEnd}
              onChange={(e) => setCustomEnd(e.target.value)}
              className="mt-1 rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900 focus:border-indigo-500 focus:outline-none focus:ring-1 focus:ring-indigo-500"
            />
          </div>
          <Button type="button" onClick={handleApplyCustom} className="py-1.5 text-xs">
            Apply Range
          </Button>
          <span className="text-[11px] text-slate-500">Maximum supported range: 90 days.</span>
        </div>
      )}

      {validationError && (
        <p role="alert" className="mt-2 text-xs font-medium text-rose-600">
          {validationError}
        </p>
      )}
    </div>
  )
}
