import { useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  BookOpen,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Globe,
  SearchCheck,
} from 'lucide-react'
import { Badge } from '../ui/Badge'
import type {
  NormalizedResearchSource,
  ResearchReportOutput,
  ResearchReportStatus,
  ResearchSourceRead,
} from '../../types/research'

function isSafeHttpUrl(rawUrl: string): boolean {
  try {
    const parsed = new URL(rawUrl)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}

export function researchStatusBadge(status: ResearchReportStatus): {
  label: string
  variant: 'emerald' | 'amber' | 'rose'
} {
  if (status === 'completed') {
    return { label: 'Research Complete', variant: 'emerald' }
  }
  if (status === 'partial') {
    return { label: 'Partial Report', variant: 'amber' }
  }
  if (status === 'insufficient_evidence') {
    return { label: 'Insufficient Evidence', variant: 'amber' }
  }
  return { label: 'Research Failed', variant: 'rose' }
}

type RenderableSource = NormalizedResearchSource | ResearchSourceRead

function getSourceId(src: RenderableSource): string {
  return 'source_reference' in src ? src.source_reference : src.source_id
}

interface ResearchReportViewerProps {
  report: ResearchReportOutput
  sources: RenderableSource[]
  reportId?: string | null
  searchAttempts?: number | null
  iterations?: number | null
  durationMs?: number | null
  estimatedCredits?: number | null
  stagesCompleted?: string[]
  showOpenInResearchLink?: boolean
}

export function ResearchReportViewer({
  report,
  sources,
  reportId,
  searchAttempts,
  iterations,
  durationMs,
  estimatedCredits,
  stagesCompleted,
  showOpenInResearchLink = false,
}: ResearchReportViewerProps) {
  const [sourcesOpen, setSourcesOpen] = useState(true)
  const badge = researchStatusBadge(report.status)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant={badge.variant}>{badge.label}</Badge>
          {typeof searchAttempts === 'number' && (
            <Badge variant="slate">{searchAttempts} searches</Badge>
          )}
          {typeof iterations === 'number' && (
            <Badge variant="slate">{iterations} iterations</Badge>
          )}
          {typeof estimatedCredits === 'number' && (
            <Badge variant="indigo">~{estimatedCredits.toFixed(1)} est. credits</Badge>
          )}
          {typeof durationMs === 'number' && (
            <span className="text-xs text-slate-500">{durationMs} ms</span>
          )}
        </div>
        {showOpenInResearchLink && reportId && (
          <Link
            to={`/research?report=${reportId}`}
            className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100"
          >
            <SearchCheck className="h-3.5 w-3.5" />
            Open Saved Report
          </Link>
        )}
      </div>

      {report.status === 'partial' && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
          <span>
            Partial Report: Research reached a search/iteration budget limit or encountered open
            questions. Limitations and unanswered questions are documented below.
          </span>
        </div>
      )}

      {report.status === 'insufficient_evidence' && (
        <div
          role="status"
          className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
          <span>
            Insufficient Verified Evidence: External web searches did not yield enough verifiable
            sources to draw reliable conclusions.
          </span>
        </div>
      )}

      {stagesCompleted && stagesCompleted.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {stagesCompleted.map((stage, idx) => (
            <span
              key={`${stage}-${idx}`}
              className="rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] text-slate-600"
            >
              {idx + 1}. {stage}
            </span>
          ))}
        </div>
      )}

      <div className="space-y-3 rounded-lg border border-slate-200 bg-white p-4">
        <div>
          <h3 className="text-base font-semibold text-slate-900">{report.title}</h3>
          <p className="mt-0.5 text-xs text-slate-500">Objective: {report.objective}</p>
        </div>

        <div>
          <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
            Executive Summary
          </h4>
          <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
            {report.executive_summary}
          </p>
        </div>

        {report.key_findings.length > 0 && (
          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Key Findings
            </h4>
            <ul className="mt-1.5 space-y-1.5 text-sm text-slate-800">
              {report.key_findings.map((finding, idx) => (
                <li key={idx} className="rounded-md bg-slate-50 px-3 py-2">
                  <span>{finding.statement}</span>
                  {finding.source_ids.length > 0 && (
                    <span className="ml-2 inline-flex flex-wrap gap-1">
                      {finding.source_ids.map((sid) => (
                        <Badge key={sid} variant="indigo">
                          {sid}
                        </Badge>
                      ))}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {report.comparison.length > 0 && (
          <div className="overflow-x-auto">
            <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">
              Structured Comparison
            </h4>
            <table className="min-w-full divide-y divide-slate-200 rounded-md border border-slate-200 text-xs">
              <thead className="bg-slate-50 text-left font-semibold text-slate-700">
                <tr>
                  <th className="px-3 py-2">Criterion</th>
                  <th className="px-3 py-2">Evidence Comparison</th>
                  <th className="px-3 py-2">Sources</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white">
                {report.comparison.map((row, idx) => (
                  <tr key={idx}>
                    <td className="px-3 py-2 font-medium text-slate-900">{row.criterion}</td>
                    <td className="px-3 py-2 text-slate-700">{row.details.join(' | ')}</td>
                    <td className="px-3 py-2">
                      <div className="flex flex-wrap gap-1">
                        {row.source_ids.map((sid) => (
                          <Badge key={sid} variant="indigo">
                            {sid}
                          </Badge>
                        ))}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {report.sections.map((section, idx) => (
          <div key={idx} className="border-t border-slate-100 pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-sm font-semibold text-slate-900">{section.heading}</h4>
              <div className="flex flex-wrap gap-1">
                {section.source_ids.map((sid) => (
                  <Badge key={sid} variant="slate">
                    {sid}
                  </Badge>
                ))}
              </div>
            </div>
            <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-slate-700">
              {section.content}
            </p>
          </div>
        ))}

        <div className="border-t border-slate-100 pt-3">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
            Conclusion
          </h4>
          <p className="mt-1 whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
            {report.conclusion}
          </p>
        </div>

        {report.recommendations.length > 0 && (
          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Recommendations
            </h4>
            <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-slate-700">
              {report.recommendations.map((rec, idx) => (
                <li key={idx}>{rec}</li>
              ))}
            </ul>
          </div>
        )}

        {(report.limitations.length > 0 || report.unanswered_questions.length > 0) && (
          <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
            <p className="font-semibold text-slate-800">Limitations & Unanswered Questions</p>
            <ul className="mt-1 list-disc space-y-1 pl-4">
              {report.limitations.map((lim, idx) => (
                <li key={`lim-${idx}`}>{lim}</li>
              ))}
              {report.unanswered_questions.map((uq, idx) => (
                <li key={`uq-${idx}`}>Open question: {uq}</li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {sources.length > 0 && (
        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
          <button
            type="button"
            onClick={() => setSourcesOpen((prev) => !prev)}
            className="flex w-full items-center justify-between text-left text-xs font-semibold text-slate-700"
          >
            <span className="flex items-center gap-1.5">
              <BookOpen className="h-3.5 w-3.5 text-indigo-600" />
              Validated Web Sources ({sources.length})
            </span>
            {sourcesOpen ? (
              <ChevronUp className="h-4 w-4 text-slate-500" />
            ) : (
              <ChevronDown className="h-4 w-4 text-slate-500" />
            )}
          </button>

          {sourcesOpen && (
            <ul className="mt-2.5 space-y-2 text-xs">
              {sources.map((src) => {
                const sid = getSourceId(src)
                const safeLink = isSafeHttpUrl(src.url)
                return (
                  <li key={sid} className="rounded-md border border-slate-200 bg-white p-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="indigo">{sid}</Badge>
                        {safeLink ? (
                          <a
                            href={src.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 font-medium text-indigo-700 hover:underline"
                          >
                            {src.title}
                            <ExternalLink className="h-3 w-3 shrink-0" />
                          </a>
                        ) : (
                          <span className="font-medium text-slate-800">{src.title}</span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                        <Globe className="h-3 w-3" />
                        <span>{src.domain}</span>
                        {src.published_at && <span>• {src.published_at}</span>}
                      </div>
                    </div>
                    <p className="mt-1.5 whitespace-pre-wrap text-slate-600">
                      {src.content_excerpt}
                    </p>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}
