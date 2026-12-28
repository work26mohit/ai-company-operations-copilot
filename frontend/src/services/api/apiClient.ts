import axios, { type AxiosError, type InternalAxiosRequestConfig } from 'axios'
import type { AuthResponse } from '../../types/auth'
import { getCookie } from '../../utils/cookies'
import { clearAccessToken, getAccessToken, setAccessToken } from '../auth/tokenStore'

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1'])

export function resolveApiBaseUrl(
  configuredUrl: string | undefined = import.meta.env.VITE_API_BASE_URL?.toString(),
  currentHostname: string | undefined = typeof window !== 'undefined'
    ? window.location.hostname
    : undefined,
): string {
  const raw = configuredUrl?.trim()
  if (!raw) {
    return '/api/v1'
  }
  if (raw.startsWith('/')) {
    return raw
  }
  try {
    const parsed = new URL(raw)
    if (
      currentHostname &&
      LOOPBACK_HOSTS.has(parsed.hostname) &&
      LOOPBACK_HOSTS.has(currentHostname) &&
      parsed.hostname !== currentHostname
    ) {
      // Align loopback hosts (localhost vs 127.0.0.1) so CSRF & HttpOnly cookies share origin scope.
      parsed.hostname = currentHostname
      return parsed.toString().replace(/\/+$/, '')
    }
  } catch {
    // Preserve non-URL configured base strings unchanged.
  }
  return raw.replace(/\/+$/, '')
}

const API_BASE_URL = resolveApiBaseUrl()

const CSRF_COOKIE_NAME = 'copilot_csrf_token'

interface RetryableRequestConfig extends InternalAxiosRequestConfig {
  _retry?: boolean
}

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
  timeout: 15000,
  headers: {
    'Content-Type': 'application/json',
  },
})

let unauthorizedHandler: (() => void) | null = null
let activeRefreshPromise: Promise<AuthResponse | null> | null = null

export function registerUnauthorizedHandler(handler: () => void): void {
  unauthorizedHandler = handler
}

const AUTH_NO_RETRY_PATHS = ['/auth/login', '/auth/register', '/auth/refresh', '/auth/logout']
const NON_SESSION_401_ERROR_CODES = new Set([
  'invalid_current_password',
  'invalid_admin_password',
  'invalid_credentials',
])

async function _executeRefreshRequest(): Promise<AuthResponse | null> {
  try {
    const csrfToken = getCookie(CSRF_COOKIE_NAME)
    if (!csrfToken) {
      clearAccessToken()
      return null
    }
    const response = await apiClient.post<AuthResponse>(
      '/auth/refresh',
      {},
      {
        headers: {
          'X-CSRF-Token': csrfToken,
        },
      },
    )
    setAccessToken(response.data.access_token)
    return response.data
  } catch {
    clearAccessToken()
    return null
  }
}

export async function performSingleFlightRefresh(): Promise<AuthResponse | null> {
  if (activeRefreshPromise) {
    return activeRefreshPromise
  }

  activeRefreshPromise = (async () => {
    try {
      const webLocks = typeof navigator !== 'undefined' ? navigator.locks : undefined
      if (webLocks && typeof webLocks.request === 'function') {
        try {
          return await webLocks.request('copilot_auth_refresh', async () => _executeRefreshRequest())
        } catch {
          return await _executeRefreshRequest()
        }
      }
      return await _executeRefreshRequest()
    } finally {
      activeRefreshPromise = null
    }
  })()

  return activeRefreshPromise
}

apiClient.interceptors.request.use((config) => {
  const token = getAccessToken()
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }

  const url = config.url ?? ''
  const method = (config.method ?? 'get').toLowerCase()
  const isMutating = method === 'post' || method === 'put' || method === 'patch' || method === 'delete'
  if (url.includes('/auth/refresh') || url.includes('/auth/logout') || isMutating) {
    const csrfToken = getCookie(CSRF_COOKIE_NAME)
    if (csrfToken) {
      config.headers['X-CSRF-Token'] = csrfToken
    }
  }
  return config
})

apiClient.interceptors.response.use(
  (response) => response,
  async (error: AxiosError) => {
    const originalRequest = error.config as RetryableRequestConfig | undefined
    const status = error.response?.status
    const requestUrl = originalRequest?.url ?? ''

    const isAuthLifecycleEndpoint = AUTH_NO_RETRY_PATHS.some((path) =>
      requestUrl.includes(path),
    )
    const responseData = error.response?.data as { code?: unknown } | undefined
    const errorCode = typeof responseData?.code === 'string' ? responseData.code.trim() : null
    const isNonSessionAuthError =
      errorCode !== null && NON_SESSION_401_ERROR_CODES.has(errorCode)

    if (
      status === 401 &&
      originalRequest &&
      !originalRequest._retry &&
      !isAuthLifecycleEndpoint &&
      !isNonSessionAuthError
    ) {
      originalRequest._retry = true
      const refreshed = await performSingleFlightRefresh()
      if (refreshed?.access_token) {
        originalRequest.headers.Authorization = `Bearer ${refreshed.access_token}`
        return apiClient(originalRequest)
      }
      unauthorizedHandler?.()
    }

    return Promise.reject(error)
  },
)
