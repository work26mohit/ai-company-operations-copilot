import type {
  AuthConfigResponse,
  AuthResponse,
  ChangePasswordPayload,
  HealthResponse,
  LoginPayload,
  MessageResponse,
  RegisterPayload,
  User,
  UserListResponse,
} from '../../types/auth'
import { apiClient, performSingleFlightRefresh } from '../api/apiClient'
import { clearAccessToken, setAccessToken } from './tokenStore'

export const authService = {
  async getAuthConfig(): Promise<AuthConfigResponse> {
    const response = await apiClient.get<AuthConfigResponse>('/auth/config')
    return response.data
  },

  async register(payload: RegisterPayload): Promise<User> {
    const response = await apiClient.post<User>('/auth/register', payload)
    return response.data
  },

  async login(payload: LoginPayload): Promise<AuthResponse> {
    const response = await apiClient.post<AuthResponse>('/auth/login', payload)
    setAccessToken(response.data.access_token)
    return response.data
  },

  async restoreSession(): Promise<AuthResponse | null> {
    return performSingleFlightRefresh()
  },

  async logout(): Promise<void> {
    try {
      await apiClient.post('/auth/logout', {})
    } finally {
      clearAccessToken()
    }
  },

  async getMe(): Promise<User> {
    const response = await apiClient.get<User>('/users/me')
    return response.data
  },

  async listUsers(): Promise<UserListResponse> {
    const response = await apiClient.get<UserListResponse>('/users')
    return response.data
  },

  async getHealth(): Promise<HealthResponse> {
    const response = await apiClient.get<HealthResponse>('/health')
    return response.data
  },

  async changePassword(payload: ChangePasswordPayload): Promise<MessageResponse> {
    const response = await apiClient.post<MessageResponse>('/auth/change-password', payload)
    return response.data
  },
}
