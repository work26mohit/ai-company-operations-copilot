import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle,
  Archive,
  BookOpen,
  Bot,
  Briefcase,
  Check,
  CheckSquare,
  ChevronDown,
  ChevronUp,
  Clock,
  Cpu,
  Edit3,
  FileText,
  Lock,
  MessageSquarePlus,
  SearchCheck,
  Send,
  ShieldAlert,
  Wrench,
  X,
} from 'lucide-react'
import { ResearchReportViewer } from '../../components/research/ResearchReportViewer'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { agentService } from '../../services/agents/agentService'
import { approvalService } from '../../services/approvals/approvalService'
import { conversationService } from '../../services/conversations/conversationService'
import type {
  AgentCapabilitiesResponse,
  AgentRunRead,
  AgentRunResponse,
  AnswerStatus,
  OperationsStatus,
} from '../../types/agent'
import type { PendingApprovalSummary } from '../../types/approval'
import type { ConversationMessageRead, ConversationRead } from '../../types/conversation'
import { extractApiErrorInfo, extractApiErrorMessage, type ParsedApiError } from '../../utils/errors'

const EXAMPLE_PROMPTS = [
  'Research the main features of LangGraph for stateful AI agents.',
  'Find order ORD-1001, check its payment status and refund eligibility.',
  'Request a $25.00 refund for ORD-1001 due to damaged packaging.',
  'Create a medium priority support ticket for CUST-1001 about ORD-1001 delivery feedback.',
  'How many annual leave days do employees receive?',
  'Calculate 145 * 24',
]

function answerStatusBadge(status: AnswerStatus): {
  label: string
  variant: 'emerald' | 'amber' | 'rose'
} {
  if (status === 'answered') {
    return { label: 'Grounded Answer', variant: 'emerald' }
  }
  if (status === 'partial_answer') {
    return { label: 'Partial Answer', variant: 'amber' }
  }
  return { label: 'Insufficient Evidence', variant: 'rose' }
}

function operationsStatusBadge(status: OperationsStatus): {
  label: string
  variant: 'emerald' | 'amber' | 'rose' | 'indigo' | 'slate'
} {
  if (status === 'completed' || status === 'approved_executed') {
    return {
      label: status === 'approved_executed' ? 'Approved & Executed' : 'Business Lookup',
      variant: 'emerald',
    }
  }
  if (status === 'pending_approval') {
    return { label: 'Pending Approval', variant: 'amber' }
  }
  if (status === 'read_only_refusal') {
    return { label: 'Direct Mutation Blocked', variant: 'amber' }
  }
  if (status === 'not_found' || status === 'rejected' || status === 'approval_failed') {
    return {
      label:
        status === 'rejected'
          ? 'Approval Rejected'
          : status === 'approval_failed'
            ? 'Approval Failed'
            : 'Record Not Found',
      variant: 'rose',
    }
  }
  if (status === 'cancelled' || status === 'expired') {
    return { label: status === 'cancelled' ? 'Cancelled' : 'Expired', variant: 'slate' }
  }
  if (status === 'partial') {
    return { label: 'Partial Result', variant: 'amber' }
  }
  return { label: 'Reference Needed', variant: 'amber' }
}

interface RenderTurn {
  id: string
  userMessage: string
  assistantMessage: string
  result?: AgentRunResponse
  displayMetadata?: Record<string, unknown> | null
}

export function AssistantPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const activeConversationId = searchParams.get('c')

  const [capabilities, setCapabilities] = useState<AgentCapabilitiesResponse | null>(null)
  const [recentRuns, setRecentRuns] = useState<AgentRunRead[]>([])
  const [conversations, setConversations] = useState<ConversationRead[]>([])
  const [persistedMessages, setPersistedMessages] = useState<ConversationMessageRead[]>([])
  const [activePendingApproval, setActivePendingApproval] =
    useState<PendingApprovalSummary | null>(null)
  const [runDetailsById, setRunDetailsById] = useState<Record<string, AgentRunResponse>>({})
  const [adHocTurns, setAdHocTurns] = useState<RenderTurn[]>([])

  const [message, setMessage] = useState('')
  const [formError, setFormError] = useState<string | null>(null)
  const [formErrorInfo, setFormErrorInfo] = useState<ParsedApiError | null>(null)
  const [isLoadingMeta, setIsLoadingMeta] = useState(true)
  const [isLoadingThread, setIsLoadingThread] = useState(false)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isCancellingApproval, setIsCancellingApproval] = useState(false)
  const [expandedSources, setExpandedSources] = useState<Record<string, boolean>>({})

  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState('')

  const { showToast } = useToast()

  const toggleSources = (runId: string) => {
    setExpandedSources((prev) => ({ ...prev, [runId]: !(prev[runId] ?? true) }))
  }

  const loadConversationDetail = useCallback(
    async (convId: string) => {
      setIsLoadingThread(true)
      try {
        const detail = await conversationService.getConversation(convId)
        setPersistedMessages(detail.messages)
        setActivePendingApproval(detail.pending_approval)
      } catch (err) {
        showToast(extractApiErrorMessage(err, 'Unable to load conversation messages'), 'error')
      } finally {
        setIsLoadingThread(false)
      }
    },
    [showToast],
  )

  const initialUrlConvIdRef = useRef<string | null>(searchParams.get('c'))
  const hasLoadedWorkspaceRef = useRef(false)

  const loadWorkspaceData = useCallback(async () => {
    setIsLoadingMeta(true)
    try {
      const [capsRes, runsRes, convsRes] = await Promise.allSettled([
        agentService.getCapabilities(),
        agentService.listRuns(8),
        conversationService.listConversations(false, 30),
      ])

      const errors: string[] = []
      if (capsRes.status === 'fulfilled') {
        setCapabilities(capsRes.value)
      } else {
        errors.push(extractApiErrorMessage(capsRes.reason, 'Capabilities unavailable'))
      }

      if (runsRes.status === 'fulfilled') {
        setRecentRuns(runsRes.value.items)
      } else {
        errors.push(extractApiErrorMessage(runsRes.reason, 'Unable to load recent runs'))
      }

      if (convsRes.status === 'fulfilled') {
        const convList = convsRes.value
        setConversations(convList.items)

        const urlConvId = initialUrlConvIdRef.current
        const targetId =
          urlConvId && convList.items.some((item) => item.id === urlConvId)
            ? urlConvId
            : convList.items[0]?.id ?? null

        if (targetId) {
          if (targetId !== urlConvId) {
            setSearchParams({ c: targetId }, { replace: true })
          }
          await loadConversationDetail(targetId)
        } else {
          setPersistedMessages([])
          setActivePendingApproval(null)
        }
      } else {
        errors.push(extractApiErrorMessage(convsRes.reason, 'Unable to load conversations'))
      }

      if (errors.length > 0) {
        showToast(errors[0], 'error')
      }
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to load assistant workspace'), 'error')
    } finally {
      setIsLoadingMeta(false)
    }
  }, [loadConversationDetail, setSearchParams, showToast])

  useEffect(() => {
    if (hasLoadedWorkspaceRef.current) return
    hasLoadedWorkspaceRef.current = true
    void loadWorkspaceData()
  }, [loadWorkspaceData])

  const handleNewConversation = async () => {
    try {
      const created = await conversationService.createConversation()
      setConversations((prev) => [created, ...prev])
      setPersistedMessages([])
      setAdHocTurns([])
      setActivePendingApproval(null)
      setSearchParams({ c: created.id })
      setFormError(null)
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to create conversation'), 'error')
    }
  }

  const handleSelectConversation = async (convId: string) => {
    setSearchParams({ c: convId })
    setAdHocTurns([])
    setFormError(null)
    await loadConversationDetail(convId)
  }

  const handleRenameSubmit = async (convId: string) => {
    const cleaned = renameDraft.trim()
    if (!cleaned) {
      setRenamingId(null)
      return
    }
    try {
      const updated = await conversationService.renameConversation(convId, cleaned)
      setConversations((prev) => prev.map((c) => (c.id === convId ? updated : c)))
      setRenamingId(null)
      showToast('Conversation renamed', 'success')
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to rename conversation'), 'error')
    }
  }

  const handleArchiveConversation = async (convId: string) => {
    try {
      await conversationService.archiveConversation(convId)
      const remaining = conversations.filter((c) => c.id !== convId)
      setConversations(remaining)
      if (activeConversationId === convId) {
        const nextId = remaining[0]?.id
        if (nextId) {
          setSearchParams({ c: nextId })
          await loadConversationDetail(nextId)
        } else {
          setSearchParams({})
          setPersistedMessages([])
          setActivePendingApproval(null)
        }
      }
      showToast('Conversation archived', 'info')
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to archive conversation'), 'error')
    }
  }

  const handleCancelPendingApproval = async () => {
    if (!activePendingApproval) return
    setIsCancellingApproval(true)
    try {
      const res = await approvalService.cancelRequest(
        activePendingApproval.id,
        'Cancelled from Assistant thread',
      )
      showToast(res.resumed_response ?? 'Approval cancelled', 'info')
      if (activeConversationId) {
        await loadConversationDetail(activeConversationId)
      }
      const [convList, runs] = await Promise.all([
        conversationService.listConversations(false, 30),
        agentService.listRuns(8),
      ])
      setConversations(convList.items)
      setRecentRuns(runs.items)
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Failed to cancel approval request'), 'error')
    } finally {
      setIsCancellingApproval(false)
    }
  }

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault()
    const trimmed = message.trim()
    if (!trimmed) {
      setFormError('Enter a message for the AI Assistant.')
      return
    }
    const maxChars = capabilities?.limits?.max_input_chars ?? 4000
    if (trimmed.length > maxChars) {
      setFormError(`Message exceeds maximum allowed length of ${maxChars} characters.`)
      return
    }

    setFormError(null)
    setFormErrorInfo(null)
    setIsSubmitting(true)
    try {
      let targetConvId = activeConversationId
      if (!targetConvId) {
        try {
          const created = await conversationService.createConversation()
          targetConvId = created.id
          setConversations((prev) => [created, ...prev])
          setSearchParams({ c: created.id })
        } catch {
          targetConvId = null
        }
      }

      const result = await agentService.runAgent(trimmed, targetConvId)
      setRunDetailsById((prev) => ({ ...prev, [result.run_id]: result }))
      setMessage('')

      if (result.requires_approval && result.pending_approval) {
        setActivePendingApproval(result.pending_approval)
      }

      if (targetConvId) {
        const [detail, convList, runs] = await Promise.all([
          conversationService.getConversation(targetConvId),
          conversationService.listConversations(false, 30),
          agentService.listRuns(8),
        ])
        setPersistedMessages(detail.messages)
        setActivePendingApproval(detail.pending_approval ?? result.pending_approval ?? null)
        setConversations(convList.items)
        setRecentRuns(runs.items)
        if (detail.messages.length === 0) {
          setAdHocTurns((prev) => [
            ...prev,
            { id: result.run_id, userMessage: trimmed, assistantMessage: result.final_response, result },
          ])
        }
      } else {
        setAdHocTurns((prev) => [
          ...prev,
          { id: result.run_id, userMessage: trimmed, assistantMessage: result.final_response, result },
        ])
        const runs = await agentService.listRuns(8)
        setRecentRuns(runs.items)
      }
    } catch (err) {
      const parsed = extractApiErrorInfo(err, 'Failed to run assistant request')
      setFormError(parsed.message)
      setFormErrorInfo(parsed)
      showToast(parsed.message, 'error')
    } finally {
      setIsSubmitting(false)
    }
  }

  const displayedTurns = useMemo<RenderTurn[]>(() => {
    if (persistedMessages.length === 0) {
      return adHocTurns
    }
    const turns: RenderTurn[] = []
    let pendingUserMsg: ConversationMessageRead | null = null
    for (const msg of persistedMessages) {
      if (msg.role === 'user') {
        if (pendingUserMsg) {
          turns.push({
            id: pendingUserMsg.id,
            userMessage: pendingUserMsg.content,
            assistantMessage: '',
          })
        }
        pendingUserMsg = msg
      } else {
        const linkedRun = msg.agent_run_id ? runDetailsById[msg.agent_run_id] : undefined
        if (pendingUserMsg) {
          turns.push({
            id: msg.agent_run_id ?? msg.id,
            userMessage: pendingUserMsg.content,
            assistantMessage: msg.content,
            result: linkedRun,
            displayMetadata: msg.display_metadata,
          })
          pendingUserMsg = null
        } else {
          turns.push({
            id: msg.id,
            userMessage: 'Workflow Resolution Update',
            assistantMessage: msg.content,
            result: linkedRun,
            displayMetadata: msg.display_metadata,
          })
        }
      }
    }
    if (pendingUserMsg) {
      turns.push({
        id: pendingUserMsg.id,
        userMessage: pendingUserMsg.content,
        assistantMessage: '',
      })
    }
    return turns
  }, [adHocTurns, persistedMessages, runDetailsById])

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">AI Assistant</h1>
          <p className="mt-1 text-sm text-slate-600">
            Phase 6 Persistent Multi-Turn Conversations, Operations Agent (with Human Approvals),
            Knowledge Assistant RAG, and general tools.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="emerald">Operations &amp; HITL Active</Badge>
          <Badge variant="emerald">Knowledge RAG Active</Badge>
          <Badge variant="indigo">Phase 6</Badge>
        </div>
      </div>

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Conversation Sidebar */}
        <div className="space-y-4 lg:col-span-3">
          <Card
            title="Conversations"
            description="Persistent owner-isolated threads"
            action={
              <Button
                type="button"
                variant="secondary"
                onClick={() => void handleNewConversation()}
                aria-label="New Conversation"
              >
                <MessageSquarePlus className="h-4 w-4" />
                New
              </Button>
            }
          >
            {conversations.length === 0 ? (
              <p className="text-xs text-slate-500">
                No conversations yet. Send a prompt to start a persistent thread.
              </p>
            ) : (
              <ul className="space-y-1.5">
                {conversations.map((conv) => {
                  const isActive = conv.id === activeConversationId
                  const isEditing = renamingId === conv.id
                  return (
                    <li
                      key={conv.id}
                      className={`rounded-lg border p-2.5 text-xs transition ${
                        isActive
                          ? 'border-indigo-400 bg-indigo-50/70'
                          : 'border-slate-200 bg-white hover:border-slate-300'
                      }`}
                    >
                      {isEditing ? (
                        <div className="flex items-center gap-1">
                          <input
                            type="text"
                            aria-label="Conversation title"
                            value={renameDraft}
                            onChange={(e) => setRenameDraft(e.target.value)}
                            className="w-full rounded border border-slate-300 px-2 py-1 text-xs text-slate-900"
                          />
                          <button
                            type="button"
                            aria-label="Save title"
                            onClick={() => void handleRenameSubmit(conv.id)}
                            className="rounded p-1 text-emerald-700 hover:bg-emerald-50"
                          >
                            <Check className="h-3.5 w-3.5" />
                          </button>
                          <button
                            type="button"
                            aria-label="Cancel rename"
                            onClick={() => setRenamingId(null)}
                            className="rounded p-1 text-slate-500 hover:bg-slate-100"
                          >
                            <X className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      ) : (
                        <div className="flex items-start justify-between gap-2">
                          <button
                            type="button"
                            onClick={() => void handleSelectConversation(conv.id)}
                            className="min-w-0 flex-1 text-left"
                          >
                            <p className="truncate font-semibold text-slate-900">{conv.title}</p>
                            <div className="mt-1 flex items-center gap-1.5 text-[11px] text-slate-500">
                              <span>{conv.message_count} msgs</span>
                              {conv.has_pending_approval && (
                                <Badge variant="amber">Pending Approval</Badge>
                              )}
                            </div>
                          </button>
                          <div className="flex shrink-0 items-center gap-0.5">
                            <button
                              type="button"
                              title="Rename conversation"
                              aria-label={`Rename ${conv.title}`}
                              onClick={() => {
                                setRenamingId(conv.id)
                                setRenameDraft(conv.title)
                              }}
                              className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                            >
                              <Edit3 className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              title="Archive conversation"
                              aria-label={`Archive ${conv.title}`}
                              onClick={() => void handleArchiveConversation(conv.id)}
                              className="rounded p-1 text-slate-400 hover:bg-rose-50 hover:text-rose-700"
                            >
                              <Archive className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </div>
                      )}
                    </li>
                  )
                })}
              </ul>
            )}
          </Card>
        </div>

        {/* Main Chat + Workflow Output */}
        <div className="space-y-6 lg:col-span-6">
          {activePendingApproval && (
            <div
              role="status"
              className="space-y-2 rounded-xl border border-amber-300 bg-amber-50 p-4 text-xs text-amber-950"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <CheckSquare className="h-4 w-4 text-amber-700" />
                  <span className="font-semibold uppercase tracking-wide">
                    Pending Human Approval ({activePendingApproval.status})
                  </span>
                  <Badge variant="rose">Risk: {activePendingApproval.risk_level}</Badge>
                </div>
                <span className="font-mono text-[11px] text-amber-800">
                  {activePendingApproval.action_type}
                </span>
              </div>
              <p className="text-sm font-medium text-amber-950">
                {activePendingApproval.action_summary}
              </p>
              <p className="text-[11px] text-amber-800">
                Thread paused at LangGraph checkpoint until an administrator approves or rejects,
                or until you cancel this request. Expires:{' '}
                {new Date(activePendingApproval.expires_at).toLocaleString()}
              </p>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <Link
                  to="/approvals"
                  className="inline-flex items-center gap-1 rounded-lg bg-amber-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-800"
                >
                  Open Approvals Queue
                </Link>
                {activePendingApproval.status === 'pending' && (
                  <Button
                    type="button"
                    variant="secondary"
                    isLoading={isCancellingApproval}
                    onClick={() => void handleCancelPendingApproval()}
                  >
                    Cancel Pending Request
                  </Button>
                )}
              </div>
            </div>
          )}

          <Card
            title="Ask the Assistant"
            description="Multi-turn context persists in PostgreSQL checkpoints across reloads."
          >
            <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
              <div>
                <label htmlFor="assistant-message" className="sr-only">
                  Assistant message
                </label>
                <textarea
                  id="assistant-message"
                  rows={3}
                  placeholder="Ask a question or request a calculation, Knowledge Base answer, or current time..."
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                  disabled={isSubmitting || Boolean(activePendingApproval)}
                  className="block w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200 disabled:bg-slate-50"
                />
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-medium text-slate-500">Examples:</span>
                {EXAMPLE_PROMPTS.map((sample) => (
                  <button
                    key={sample}
                    type="button"
                    disabled={isSubmitting || Boolean(activePendingApproval)}
                    onClick={() => {
                      setMessage(sample)
                      setFormError(null)
                    }}
                    className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700 transition hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-50"
                  >
                    {sample}
                  </button>
                ))}
              </div>

              {formError && (
                <div
                  role="alert"
                  className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-sm font-medium ${
                    formErrorInfo?.category === 'guardrail'
                      ? 'border-amber-300 bg-amber-50 text-amber-900'
                      : 'border-rose-200 bg-rose-50 text-rose-700'
                  }`}
                >
                  <span>{formError}</span>
                  {formErrorInfo?.canSafeRetry && !isSubmitting && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.preventDefault()
                        void handleSubmit(e as unknown as FormEvent)
                      }}
                      className="rounded bg-white px-2.5 py-1 text-xs font-semibold text-slate-800 shadow-sm ring-1 ring-slate-300 hover:bg-slate-50"
                    >
                      Retry safely
                    </button>
                  )}
                </div>
              )}

              <div className="flex items-center justify-between gap-3">
                <span className="text-xs text-slate-500">
                  {message.trim().length} / {capabilities?.limits?.max_input_chars ?? 4000} chars
                </span>
                <Button
                  type="submit"
                  isLoading={isSubmitting}
                  disabled={Boolean(activePendingApproval)}
                >
                  <Send className="h-4 w-4" />
                  {isSubmitting ? 'Running Workflow...' : 'Send Prompt'}
                </Button>
              </div>
            </form>
          </Card>

          {isLoadingThread ? (
            <Card>
              <p className="text-sm text-slate-500">Loading conversation history...</p>
            </Card>
          ) : (
            displayedTurns.length > 0 && (
              <div className="space-y-4">
                {displayedTurns.map((entry) => {
                  const res = entry.result
                  const metaOps =
                    typeof entry.displayMetadata?.operations_status === 'string'
                      ? (entry.displayMetadata.operations_status as OperationsStatus)
                      : undefined
                  const effectiveOpsStatus = res?.operations_status ?? metaOps
                  const metaIntent =
                    typeof entry.displayMetadata?.detected_intent === 'string'
                      ? entry.displayMetadata.detected_intent
                      : undefined
                  const effectiveIntent = res?.detected_intent ?? metaIntent

                  return (
                    <Card key={entry.id}>
                      <div className="space-y-4">
                        <div className="rounded-lg bg-slate-100 px-4 py-3">
                          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                            You
                          </p>
                          <p className="mt-1 text-sm text-slate-900">{entry.userMessage}</p>
                        </div>

                        {entry.assistantMessage && (
                          <div className="space-y-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <Bot className="h-4 w-4 text-indigo-600" />
                                <span className="text-xs font-semibold uppercase tracking-wide text-indigo-700">
                                  Assistant
                                </span>
                                {effectiveIntent && (
                                  <Badge variant="indigo">Intent: {effectiveIntent}</Badge>
                                )}
                                {res?.answer_status && (
                                  <Badge variant={answerStatusBadge(res.answer_status).variant}>
                                    {answerStatusBadge(res.answer_status).label}
                                  </Badge>
                                )}
                                {effectiveOpsStatus && (
                                  <Badge variant={operationsStatusBadge(effectiveOpsStatus).variant}>
                                    {operationsStatusBadge(effectiveOpsStatus).label}
                                  </Badge>
                                )}
                                {res?.fallback_used && (
                                  <Badge variant="amber">Fallback Used</Badge>
                                )}
                              </div>
                              {res && (
                                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                                  {res.actual_model && (
                                    <span className="font-mono">{res.actual_model}</span>
                                  )}
                                  <span>• {res.duration_ms} ms</span>
                                  {res.token_usage.total_tokens !== null &&
                                    res.token_usage.total_tokens > 0 && (
                                      <span>• {res.token_usage.total_tokens} tokens</span>
                                    )}
                                </div>
                              )}
                            </div>

                            {res?.answer_status === 'insufficient_evidence' && (
                              <div
                                role="status"
                                className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
                              >
                                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                                <span>
                                  Insufficient verified evidence in your available Knowledge Base
                                  documents. No ungrounded assumptions were made.
                                </span>
                              </div>
                            )}

                            {effectiveOpsStatus === 'read_only_refusal' && (
                              <div
                                role="status"
                                className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
                              >
                                <Lock className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                                <span>
                                  Direct Unapproved Mutation Blocked: Only approval-gated
                                  `request_refund` and `create_support_ticket` actions are
                                  permitted. No business record was created or modified.
                                </span>
                              </div>
                            )}

                            {effectiveOpsStatus === 'not_found' && (
                              <div
                                role="status"
                                className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-900"
                              >
                                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
                                <span>
                                  No matching authorized business record was found within your
                                  access scope.
                                </span>
                              </div>
                            )}

                            {res?.research_report ? (
                              <ResearchReportViewer
                                report={res.research_report}
                                sources={res.research_sources ?? []}
                                reportId={res.research_report_id}
                                searchAttempts={res.research_search_attempt_count}
                                iterations={res.research_iteration_count}
                                durationMs={res.research_duration_ms}
                                estimatedCredits={res.estimated_search_credits}
                                stagesCompleted={res.research_stages_completed}
                                showOpenInResearchLink
                              />
                            ) : (
                              <>
                                <div className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
                                  {entry.assistantMessage}
                                </div>
                                {typeof entry.displayMetadata?.research_report_id === 'string' && (
                                  <div className="pt-1">
                                    <Link
                                      to={`/research?report=${entry.displayMetadata.research_report_id}`}
                                      className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100"
                                    >
                                      <SearchCheck className="h-3.5 w-3.5" />
                                      View Persisted Research Report
                                    </Link>
                                  </div>
                                )}
                              </>
                            )}

                            {res?.citations && res.citations.length > 0 && (
                              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                                <button
                                  type="button"
                                  onClick={() => toggleSources(entry.id)}
                                  className="flex w-full items-center justify-between text-left text-xs font-semibold text-slate-700"
                                >
                                  <span className="flex items-center gap-1.5">
                                    <BookOpen className="h-3.5 w-3.5 text-indigo-600" />
                                    Source References ({res.citations.length})
                                  </span>
                                  {(expandedSources[entry.id] ?? true) ? (
                                    <ChevronUp className="h-4 w-4 text-slate-500" />
                                  ) : (
                                    <ChevronDown className="h-4 w-4 text-slate-500" />
                                  )}
                                </button>

                                {(expandedSources[entry.id] ?? true) && (
                                  <ul className="mt-2.5 space-y-2 text-xs">
                                    {res.citations.map((cit) => (
                                      <li
                                        key={`${entry.id}-${cit.evidence_id}`}
                                        className="rounded-md border border-slate-200 bg-white p-2.5"
                                      >
                                        <div className="flex flex-wrap items-center justify-between gap-2">
                                          <div className="flex flex-wrap items-center gap-1.5">
                                            <Badge variant="indigo">{cit.evidence_id}</Badge>
                                            <span className="flex items-center gap-1 font-medium text-slate-900">
                                              <FileText className="h-3.5 w-3.5 text-slate-400" />
                                              {cit.document_name}
                                            </span>
                                            {cit.page_number !== null && (
                                              <Badge variant="slate">Page {cit.page_number}</Badge>
                                            )}
                                          </div>
                                          <span className="font-mono text-[11px] text-slate-500">
                                            {cit.retrieval_source} • chunk #{cit.chunk_index}
                                          </span>
                                        </div>
                                        <p className="mt-1.5 whitespace-pre-wrap text-slate-600">
                                          {cit.excerpt}
                                        </p>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                            )}

                            {res?.business_references && res.business_references.length > 0 && (
                              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                                <p className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                                  <Briefcase className="h-3.5 w-3.5 text-indigo-600" />
                                  Verified Business References ({res.business_references.length})
                                </p>
                                <div className="mt-2 flex flex-wrap gap-1.5">
                                  {res.business_references.map((ref) => (
                                    <div
                                      key={`${entry.id}-biz-${ref.record_type}-${ref.reference_id}`}
                                      className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs"
                                    >
                                      <Badge variant="indigo">{ref.reference_id}</Badge>
                                      <span className="capitalize text-slate-600">
                                        {ref.record_type}
                                      </span>
                                      {ref.status && <Badge variant="slate">{ref.status}</Badge>}
                                      {ref.summary && (
                                        <span className="text-slate-700">• {ref.summary}</span>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              </div>
                            )}

                            {res && res.tool_executions.length > 0 && (
                              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                                <p className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                                  <Wrench className="h-3.5 w-3.5" />
                                  Tool Executions ({res.tool_executions.length})
                                </p>
                                <ul className="mt-2 space-y-1.5 text-xs">
                                  {res.tool_executions.map((tool, idx) => (
                                    <li
                                      key={`${entry.id}-tool-${idx}`}
                                      className="flex items-center justify-between rounded border border-slate-200 bg-white px-2.5 py-1.5"
                                    >
                                      <span className="font-mono text-slate-800">
                                        #{idx + 1} {tool.tool_name}
                                      </span>
                                      <div className="flex items-center gap-2">
                                        <Badge
                                          variant={tool.status === 'completed' ? 'emerald' : 'rose'}
                                        >
                                          {tool.status}
                                        </Badge>
                                        <span className="text-slate-500">{tool.duration_ms} ms</span>
                                      </div>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    </Card>
                  )
                })}
              </div>
            )
          )}
        </div>

        {/* Right Panel: Gateway & Recent Telemetry */}
        <div className="space-y-6 lg:col-span-3">
          <Card title="Gateway & Tools" description="Active Phase 7 configuration">
            {isLoadingMeta ? (
              <p className="text-sm text-slate-500">Loading capabilities...</p>
            ) : capabilities ? (
              <div className="space-y-4 text-sm">
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="flex items-center gap-1.5 text-slate-600">
                      <Cpu className="h-4 w-4" /> Primary
                    </span>
                    <Badge variant={capabilities.primary_configured ? 'emerald' : 'rose'}>
                      {capabilities.primary_configured ? 'Ready' : 'Missing Key'}
                    </Badge>
                  </div>
                  <p className="font-mono text-xs text-slate-700">{capabilities.primary_model}</p>

                  {capabilities.fallback_model && (
                    <>
                      <div className="flex items-center justify-between pt-2">
                        <span className="flex items-center gap-1.5 text-slate-600">
                          <ShieldAlert className="h-4 w-4" /> Fallback
                        </span>
                        <Badge
                          variant={
                            capabilities.fallback_enabled && capabilities.fallback_configured
                              ? 'indigo'
                              : 'slate'
                          }
                        >
                          {capabilities.fallback_enabled && capabilities.fallback_configured
                            ? 'Armed'
                            : 'Inactive'}
                        </Badge>
                      </div>
                      <p className="font-mono text-xs text-slate-700">
                        {capabilities.fallback_model}
                      </p>
                    </>
                  )}
                </div>

                <div className="border-t border-slate-100 pt-3">
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Registered Safe Tools
                  </p>
                  <ul className="mt-2 space-y-2">
                    {capabilities.available_tools.map((tool) => (
                      <li key={tool.name} className="rounded-lg bg-slate-50 p-2.5 text-xs">
                        <div className="flex items-center justify-between gap-1">
                          <p className="font-mono font-semibold text-slate-900">{tool.name}</p>
                          {tool.action_classification === 'approval_required' && (
                            <Badge variant="amber">HITL</Badge>
                          )}
                        </div>
                        <p className="mt-0.5 text-slate-600">{tool.description}</p>
                      </li>
                    ))}
                  </ul>
                </div>

                {capabilities.unavailable_future_intents.length > 0 && (
                  <div className="border-t border-slate-100 pt-3">
                    <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                      Unavailable Capabilities
                    </p>
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {capabilities.unavailable_future_intents.map((intent) => (
                        <Badge key={intent} variant="slate">
                          {intent}
                        </Badge>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-sm text-rose-600">Capabilities unavailable.</p>
            )}
          </Card>

          <Card title="Recent Run Telemetry" description="Persisted execution summaries">
            {recentRuns.length === 0 ? (
              <p className="text-xs text-slate-500">No assistant runs recorded yet.</p>
            ) : (
              <ul className="divide-y divide-slate-100 text-xs">
                {recentRuns.map((run) => (
                  <li key={run.id} className="py-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <Badge
                        variant={
                          run.execution_status === 'completed'
                            ? 'emerald'
                            : run.execution_status === 'awaiting_approval'
                              ? 'amber'
                              : 'rose'
                        }
                      >
                        {run.detected_intent ?? run.execution_status}
                      </Badge>
                      <span className="flex items-center gap-1 text-slate-500">
                        <Clock className="h-3 w-3" />
                        {run.duration_ms ?? 0} ms
                      </span>
                    </div>
                    <p className="mt-1 truncate font-mono text-[11px] text-slate-600">
                      {run.actual_model ?? run.requested_model}
                      {run.total_tokens ? ` • ${run.total_tokens} tok` : ''}
                      {typeof run.citation_count === 'number'
                        ? ` • ${run.citation_count} cit`
                        : ''}
                      {typeof run.business_reference_count === 'number'
                        ? ` • ${run.business_reference_count} refs`
                        : ''}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      </div>
    </div>
  )
}
