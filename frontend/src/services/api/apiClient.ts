import axios, { type AxiosError, type InternalAxiosRequestConfig } from 'axios'
import type { AuthResponse } from '../../types/auth'
import { getCookie } from '../../utils/cookies'
import { clearAccessToken, getAccessToken, setAccessToken } from '../auth/tokenStore'

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL?.toString().trim() || 'http://localhost:8000/api/v1'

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

export async function performSingleFlightRefresh(): Promise<AuthResponse | null> {
  if (activeRefreshPromise) {
    return activeRefreshPromise
  }

  activeRefreshPromise = (async () => {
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
  if (url.includes('/auth/refresh') || url.includes('/auth/logout')) {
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

    if (
      status === 401 &&
      originalRequest &&
      !originalRequest._retry &&
      !isAuthLifecycleEndpoint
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
