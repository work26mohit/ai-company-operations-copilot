import axios from 'axios'
import type { ApiErrorPayload } from '../types/auth'

export type ApiErrorCategory =
  | 'rate_limit'
  | 'ai_initializing'
  | 'guardrail'
  | 'auth'
  | 'permission'
  | 'reconciliation'
  | 'timeout'
  | 'unavailable'
  | 'generic'

export interface ParsedApiError {
  message: string
  code: string | null
  status: number | null
  retryAfterSeconds: number | null
  canSafeRetry: boolean
  category: ApiErrorCategory
}

const GUARDRAIL_CODES = new Set([
  'guardrail_blocked',
  'direct_prompt_injection_detected',
  'input_secret_detected',
  'repeated_token_attack_detected',
  'sensitive_search_query',
  'outbound_search_blocked',
])

function parseRetryAfter(headers: Record<string, unknown> | undefined): number | null {
  if (!headers) return null
  const raw = headers['retry-after'] ?? headers['Retry-After']
  if (raw === undefined || raw === null) return null
  const parsed = Number.parseInt(String(raw).trim(), 10)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null
}

export function extractApiErrorInfo(error: unknown, fallback = 'Request failed'): ParsedApiError {
  if (axios.isAxiosError<ApiErrorPayload>(error)) {
    const status = error.response?.status ?? null
    const code =
      typeof error.response?.data?.code === 'string' && error.response.data.code.trim().length > 0
        ? error.response.data.code.trim()
        : null
    const detail =
      typeof error.response?.data?.detail === 'string' &&
      error.response.data.detail.trim().length > 0
        ? error.response.data.detail.trim()
        : null
    const retryAfterSeconds = parseRetryAfter(
      error.response?.headers as Record<string, unknown> | undefined,
    )

    if (status === 429) {
      const waitNote = retryAfterSeconds
        ? ` Please wait ${retryAfterSeconds}s before retrying.`
        : ' Please wait briefly before retrying.'
      return {
        message: detail ?? `Rate limit exceeded.${waitNote}`,
        code: code ?? 'rate_limit_exceeded',
        status,
        retryAfterSeconds,
        canSafeRetry: true,
        category: 'rate_limit',
      }
    }

    if (code === 'ai_runtime_initializing') {
      return {
        message:
          detail ?? 'AI assistant runtime is still initializing. Please wait a few seconds and retry.',
        code,
        status,
        retryAfterSeconds,
        canSafeRetry: true,
        category: 'ai_initializing',
      }
    }

    if (code && GUARDRAIL_CODES.has(code)) {
      return {
        message: detail ?? 'Request blocked by security guardrails.',
        code,
        status,
        retryAfterSeconds: null,
        canSafeRetry: false,
        category: 'guardrail',
      }
    }

    if (code === 'pending_reconciliation') {
      return {
        message:
          detail ??
          'Decision was recorded, and execution is pending reconciliation. Refresh or recover instead of submitting a duplicate request.',
        code,
        status,
        retryAfterSeconds: null,
        canSafeRetry: false,
        category: 'reconciliation',
      }
    }

    if (status === 401) {
      return {
        message: detail ?? 'Your session has expired or credentials are invalid.',
        code: code ?? 'authentication_failed',
        status,
        retryAfterSeconds: null,
        canSafeRetry: false,
        category: 'auth',
      }
    }

    if (status === 403) {
      return {
        message: detail ?? 'You do not have permission to perform this action.',
        code: code ?? 'forbidden',
        status,
        retryAfterSeconds: null,
        canSafeRetry: false,
        category: 'permission',
      }
    }

    if (status === 413) {
      return {
        message: detail ?? 'Request payload is too large. Please reduce its size.',
        code: code ?? 'payload_too_large',
        status,
        retryAfterSeconds: null,
        canSafeRetry: false,
        category: 'generic',
      }
    }

    if (error.code === 'ECONNABORTED' || error.message.toLowerCase().includes('timeout')) {
      return {
        message:
          'The request timed out waiting for a server response. Read-only queries can be retried safely; for actions or approvals, refresh status first.',
        code: code ?? 'client_timeout',
        status,
        retryAfterSeconds: null,
        canSafeRetry: true,
        category: 'timeout',
      }
    }

    if (status === 502 || status === 503) {
      return {
        message: detail ?? 'AI providers are temporarily unavailable. Please try again shortly.',
        code,
        status,
        retryAfterSeconds,
        canSafeRetry: true,
        category: 'unavailable',
      }
    }

    if (detail) {
      return {
        message: detail,
        code,
        status,
        retryAfterSeconds,
        canSafeRetry: false,
        category: 'generic',
      }
    }

    if (error.message) {
      return {
        message: error.message,
        code,
        status,
        retryAfterSeconds,
        canSafeRetry: false,
        category: 'generic',
      }
    }
  }

  if (error instanceof Error && error.message) {
    return {
      message: error.message,
      code: null,
      status: null,
      retryAfterSeconds: null,
      canSafeRetry: false,
      category: 'generic',
    }
  }

  return {
    message: fallback,
    code: null,
    status: null,
    retryAfterSeconds: null,
    canSafeRetry: false,
    category: 'generic',
  }
}

export function extractApiErrorMessage(error: unknown, fallback = 'Request failed'): string {
  return extractApiErrorInfo(error, fallback).message
}
