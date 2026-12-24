export type DatePresetKey = '7d' | '30d' | '90d' | 'custom'

export interface DateRangeSelection {
  preset: DatePresetKey
  startDate: string
  endDate: string
}

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const MS_PER_DAY = 24 * 60 * 60 * 1000

export function formatUtcDateString(date: Date): string {
  return date.toISOString().slice(0, 10)
}

export function computePresetDateRange(
  preset: Exclude<DatePresetKey, 'custom'>,
  now: Date = new Date(),
): DateRangeSelection {
  const days = preset === '7d' ? 6 : preset === '30d' ? 29 : 89
  const endUtc = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()))
  const startUtc = new Date(endUtc.getTime() - days * MS_PER_DAY)
  return {
    preset,
    startDate: formatUtcDateString(startUtc),
    endDate: formatUtcDateString(endUtc),
  }
}

export function validateDateRange(startDate: string, endDate: string): string | null {
  if (!ISO_DATE_RE.test(startDate) || !ISO_DATE_RE.test(endDate)) {
    return 'Select both start and end dates in YYYY-MM-DD format.'
  }
  const startMs = Date.parse(`${startDate}T00:00:00Z`)
  const endMs = Date.parse(`${endDate}T00:00:00Z`)
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) {
    return 'Invalid calendar date selected.'
  }
  if (endMs < startMs) {
    return 'End date cannot precede start date.'
  }
  const spanDays = Math.round((endMs - startMs) / MS_PER_DAY)
  if (spanDays > 90) {
    return 'Analytics date range cannot exceed 90 days.'
  }
  return null
}

export function formatPercent(value: number | null | undefined, unknownLabel = 'Unavailable'): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return unknownLabel
  }
  return `${(value * 100).toFixed(1)}%`
}

export function formatScore(value: number | null | undefined, unknownLabel = '—'): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return unknownLabel
  }
  return value.toFixed(3)
}

export function formatNumber(value: number | null | undefined, unknownLabel = 'Unknown'): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return unknownLabel
  }
  return value.toLocaleString()
}

export function formatLatencyMs(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return 'Unavailable'
  }
  if (value >= 1000) {
    return `${(value / 1000).toFixed(2)} s`
  }
  return `${Math.round(value)} ms`
}

export function formatEstimatedCostUsd(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return 'Unknown'
  }
  return `~$${value.toFixed(4)} (est.)`
}

export function formatLocalDateTime(iso: string | null | undefined): string {
  if (!iso) {
    return '—'
  }
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso
  }
  return d.toLocaleString()
}

export function formatDurationBetween(
  startedAt: string | null | undefined,
  completedAt: string | null | undefined,
): string {
  if (!startedAt || !completedAt) {
    return '—'
  }
  const startMs = Date.parse(startedAt)
  const endMs = Date.parse(completedAt)
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs < startMs) {
    return '—'
  }
  const diffMs = endMs - startMs
  if (diffMs < 1000) {
    return `${diffMs} ms`
  }
  return `${(diffMs / 1000).toFixed(2)} s`
}

export function isTerminalEvalStatus(status: string): boolean {
  return (
    status === 'completed' ||
    status === 'threshold_failed' ||
    status === 'failed' ||
    status === 'cancelled'
  )
}

export const METRIC_EXPLANATIONS: Record<string, string> = {
  recall_at_3: 'Fraction of expected relevant documents/chunks retrieved within the top 3 results (deterministic).',
  recall_at_5: 'Fraction of expected relevant documents/chunks retrieved within the top 5 results (deterministic).',
  recall_at_10: 'Fraction of expected relevant documents/chunks retrieved within the top 10 results (deterministic).',
  precision_at_3: 'Proportion of top 3 retrieved results matching expected relevance labels (deterministic).',
  precision_at_5: 'Proportion of top 5 retrieved results matching expected relevance labels (deterministic).',
  precision_at_10: 'Proportion of top 10 retrieved results matching expected relevance labels (deterministic).',
  mrr_at_3: 'Mean Reciprocal Rank of the first relevant item within top 3 results (deterministic).',
  mrr_at_5: 'Mean Reciprocal Rank of the first relevant item within top 5 results (deterministic).',
  mrr_at_10: 'Mean Reciprocal Rank of the first relevant item within top 10 results (deterministic).',
  hit_rate_at_3: '1.0 if at least one expected relevant item appears in top 3, else 0.0 (deterministic).',
  hit_rate_at_5: '1.0 if at least one expected relevant item appears in top 5, else 0.0 (deterministic).',
  hit_rate_at_10: '1.0 if at least one expected relevant item appears in top 10, else 0.0 (deterministic).',
  citation_reference_validity: 'Verifies cited document/chunk IDs exist in retrieved evidence (deterministic).',
  citation_ownership_access_validity: 'Verifies all cited sources belong to documents accessible to the requesting user (deterministic).',
  retrieval_permission_isolation: 'Confirms cross-tenant/unauthorized documents are excluded from retrieved candidates (deterministic).',
  insufficient_evidence_accuracy: 'Checks that negative/unanswerable cases safely decline instead of fabricating answers (deterministic).',
  citation_coverage: 'Fraction of answerable cases including valid supporting citations (deterministic).',
  expected_factual_content: 'Checks presence of required deterministic facts in expected outputs (deterministic).',
  heuristic_groundedness: 'Lexical token overlap between answer text and retrieved snippets. Heuristic only — not proof of semantic faithfulness.',
  heuristic_answer_relevance: 'Lexical keyword overlap between query terms and response text. Heuristic only — not equivalent to human judgment.',
  ragas_faithfulness: 'Optional Ragas LLM-as-a-judge metric. Skipped when EVAL_LLM_JUDGE_ENABLED=false.',
  ragas_answer_relevancy: 'Optional Ragas LLM-as-a-judge metric. Skipped when EVAL_LLM_JUDGE_ENABLED=false.',
  ragas_context_precision: 'Optional Ragas LLM-as-a-judge metric. Skipped when EVAL_LLM_JUDGE_ENABLED=false.',
  ragas_context_recall: 'Optional Ragas LLM-as-a-judge metric. Skipped when EVAL_LLM_JUDGE_ENABLED=false.',
}
