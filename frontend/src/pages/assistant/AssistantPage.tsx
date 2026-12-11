import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Bot, Clock, Cpu, Send, ShieldAlert, Wrench } from 'lucide-react'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { useToast } from '../../context/ToastContext'
import { agentService } from '../../services/agents/agentService'
import type {
  AgentCapabilitiesResponse,
  AgentRunRead,
  AgentRunResponse,
} from '../../types/agent'
import { extractApiErrorMessage } from '../../utils/errors'

interface AssistantExchange {
  id: string
  userMessage: string
  result: AgentRunResponse
}

export function AssistantPage() {
  const [capabilities, setCapabilities] = useState<AgentCapabilitiesResponse | null>(null)
  const [recentRuns, setRecentRuns] = useState<AgentRunRead[]>([])
  const [exchanges, setExchanges] = useState<AssistantExchange[]>([])
  const [message, setMessage] = useState('')
  const [formError, setFormError] = useState<string | null>(null)
  const [isLoadingMeta, setIsLoadingMeta] = useState(true)
  const [isSubmitting, setIsSubmitting] = useState(false)

  const { showToast } = useToast()

  const loadWorkspaceData = useCallback(async () => {
    setIsLoadingMeta(true)
    try {
      const [caps, runs] = await Promise.all([
        agentService.getCapabilities(),
        agentService.listRuns(8),
      ])
      setCapabilities(caps)
      setRecentRuns(runs.items)
    } catch (err) {
      showToast(extractApiErrorMessage(err, 'Unable to load assistant capabilities'), 'error')
    } finally {
      setIsLoadingMeta(false)
    }
  }, [showToast])

  useEffect(() => {
    void loadWorkspaceData()
  }, [loadWorkspaceData])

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
    setIsSubmitting(true)
    try {
      const result = await agentService.runAgent(trimmed)
      setExchanges((prev) => [
        ...prev,
        { id: result.run_id, userMessage: trimmed, result },
      ])
      setMessage('')
      const runs = await agentService.listRuns(8)
      setRecentRuns(runs.items)
    } catch (err) {
      const errMsg = extractApiErrorMessage(err, 'Failed to run assistant request')
      setFormError(errMsg)
      showToast(errMsg, 'error')
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">AI Assistant</h1>
          <p className="mt-1 text-sm text-slate-600">
            Phase 3 LangGraph foundation with LiteLLM routing, structured intent classification, and safe read-only demo tools.
          </p>
        </div>
        <Badge variant="indigo">Phase 3 Foundation</Badge>
      </div>

      <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
        <strong>Scope Notice:</strong> Each prompt executes as a stateless single-turn LangGraph run.
        Persistent conversation memory (Phase 6), Knowledge Assistant RAG Q&amp;A (Phase 4),
        Operations tools (Phase 5), and Research Agent (Phase 7) are not active yet.
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card
            title="Ask the Assistant"
            description="Try general engineering questions, math (e.g., 'What is 145 * 24?'), current server time, or platform capabilities."
          >
            <form onSubmit={(e) => void handleSubmit(e)} noValidate className="space-y-4">
              <div>
                <label htmlFor="assistant-message" className="sr-only">
                  Assistant message
                </label>
                <textarea
                  id="assistant-message"
                  rows={3}
                  placeholder="Ask a question or request a calculation / current time..."
                  value={message}
                  onChange={(e) => setMessage(e.target.value)}
                  disabled={isSubmitting}
                  className="block w-full rounded-lg border border-slate-300 bg-white px-3.5 py-2.5 text-sm text-slate-900 placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-200 disabled:bg-slate-50"
                />
              </div>

              {formError && (
                <p role="alert" className="text-sm font-medium text-rose-600">
                  {formError}
                </p>
              )}

              <div className="flex items-center justify-between gap-3">
                <span className="text-xs text-slate-500">
                  {message.trim().length} / {capabilities?.limits?.max_input_chars ?? 4000} chars
                </span>
                <Button type="submit" isLoading={isSubmitting}>
                  <Send className="h-4 w-4" />
                  {isSubmitting ? 'Running Workflow...' : 'Send Prompt'}
                </Button>
              </div>
            </form>
          </Card>

          {exchanges.length > 0 && (
            <div className="space-y-4">
              {exchanges.map((entry) => (
                <Card key={entry.id}>
                  <div className="space-y-4">
                    <div className="rounded-lg bg-slate-100 px-4 py-3">
                      <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                        You
                      </p>
                      <p className="mt-1 text-sm text-slate-900">{entry.userMessage}</p>
                    </div>

                    <div className="space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Bot className="h-4 w-4 text-indigo-600" />
                          <span className="text-xs font-semibold uppercase tracking-wide text-indigo-700">
                            Assistant
                          </span>
                          <Badge variant="indigo">Intent: {entry.result.detected_intent}</Badge>
                          {entry.result.fallback_used && (
                            <Badge variant="amber">Fallback Used</Badge>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                          {entry.result.actual_model && (
                            <span className="font-mono">{entry.result.actual_model}</span>
                          )}
                          <span>• {entry.result.duration_ms} ms</span>
                          {entry.result.token_usage.total_tokens > 0 && (
                            <span>• {entry.result.token_usage.total_tokens} tokens</span>
                          )}
                        </div>
                      </div>

                      <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800">
                        {entry.result.final_response}
                      </p>

                      {entry.result.tool_executions.length > 0 && (
                        <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                          <p className="flex items-center gap-1.5 text-xs font-semibold text-slate-700">
                            <Wrench className="h-3.5 w-3.5" />
                            Tool Executions ({entry.result.tool_executions.length})
                          </p>
                          <ul className="mt-2 space-y-1.5 text-xs">
                            {entry.result.tool_executions.map((tool, idx) => (
                              <li
                                key={`${entry.id}-tool-${idx}`}
                                className="flex items-center justify-between rounded bg-white px-2.5 py-1.5 border border-slate-200"
                              >
                                <span className="font-mono text-slate-800">{tool.tool_name}</span>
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
                  </div>
                </Card>
              ))}
            </div>
          )}
        </div>

        <div className="space-y-6">
          <Card title="Gateway & Tools" description="Active Phase 3 configuration">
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
                        <p className="font-mono font-semibold text-slate-900">{tool.name}</p>
                        <p className="mt-0.5 text-slate-600">{tool.description}</p>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="border-t border-slate-100 pt-3">
                  <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                    Unavailable (Future Phases)
                  </p>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {capabilities.unavailable_future_intents.map((intent) => (
                      <Badge key={intent} variant="slate">
                        {intent}
                      </Badge>
                    ))}
                  </div>
                </div>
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
                      <Badge variant={run.execution_status === 'completed' ? 'emerald' : 'rose'}>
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
