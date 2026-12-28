import {
  createContext,
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { registerUnauthorizedHandler } from '../services/api/apiClient'
import { authService } from '../services/auth/authService'
import { clearAccessToken } from '../services/auth/tokenStore'
import type { LoginPayload, RegisterPayload, User } from '../types/auth'

export interface AuthContextValue {
  user: User | null
  isAuthenticated: boolean
  isInitializing: boolean
  login: (payload: LoginPayload) => Promise<User>
  register: (payload: RegisterPayload) => Promise<User>
  logout: () => Promise<void>
  clearSession: () => void
  refreshUser: () => Promise<User>
}

export const AuthContext = createContext<AuthContextValue | undefined>(undefined)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [isInitializing, setIsInitializing] = useState<boolean>(true)

  useEffect(() => {
    registerUnauthorizedHandler(() => {
      clearAccessToken()
      setUser(null)
    })

    let isMounted = true
    const initSession = async () => {
      try {
        const restored = await authService.restoreSession()
        if (isMounted) {
          setUser(restored ? restored.user : null)
        }
      } finally {
        if (isMounted) {
          setIsInitializing(false)
        }
      }
    }

    void initSession()
    return () => {
      isMounted = false
    }
  }, [])

  const login = useCallback(async (payload: LoginPayload): Promise<User> => {
    const auth = await authService.login(payload)
    setUser(auth.user)
    return auth.user
  }, [])

  const register = useCallback(async (payload: RegisterPayload): Promise<User> => {
    return authService.register(payload)
  }, [])

  const logout = useCallback(async (): Promise<void> => {
    try {
      await authService.logout()
    } finally {
      clearAccessToken()
      setUser(null)
    }
  }, [])

  const clearSession = useCallback((): void => {
    clearAccessToken()
    setUser(null)
  }, [])

  const refreshUser = useCallback(async (): Promise<User> => {
    const profile = await authService.getMe()
    setUser(profile)
    return profile
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      isAuthenticated: Boolean(user),
      isInitializing,
      login,
      register,
      logout,
      clearSession,
      refreshUser,
    }),
    [user, isInitializing, login, register, logout, clearSession, refreshUser],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
