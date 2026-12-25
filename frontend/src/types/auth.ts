export type UserRole = 'admin' | 'employee'

export interface User {
  id: string
  email: string
  full_name: string
  role: UserRole
  is_active: boolean
  created_at: string
  updated_at: string
}

export interface LoginPayload {
  email: string
  password: string
}

export interface RegisterPayload {
  email: string
  full_name: string
  password: string
}

export interface AuthResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: User
}

export interface AuthConfigResponse {
  public_registration_enabled: boolean
}

export interface UserListResponse {
  items: User[]
  total: number
}

export interface HealthResponse {
  status: 'healthy' | 'unhealthy'
  environment: string
  dependencies: {
    database: 'ok' | 'unavailable'
    redis: 'ok' | 'unavailable'
  }
}

export interface ReadinessResponse {
  status: 'initializing' | 'ready' | 'degraded' | 'unavailable'
  litellm_loaded: boolean
  primary_configured: boolean
  fallback_configured: boolean
  research_configured: boolean
  last_error_category: string | null
  updated_at: string | null
}

export interface ApiErrorPayload {
  detail?: string
  code?: string
  request_id?: string
}
