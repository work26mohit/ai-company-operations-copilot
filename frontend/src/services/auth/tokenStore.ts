// Access tokens are kept strictly in JavaScript memory (never localStorage/sessionStorage).
let inMemoryAccessToken: string | null = null
let pendingPasswordChangedNotice: string | null = null

export function getAccessToken(): string | null {
  return inMemoryAccessToken
}

export function setAccessToken(token: string | null): void {
  inMemoryAccessToken = token
}

export function clearAccessToken(): void {
  inMemoryAccessToken = null
}

export function setPasswordChangedNotice(message: string): void {
  pendingPasswordChangedNotice = message
}

export function consumePasswordChangedNotice(): string | null {
  const msg = pendingPasswordChangedNotice
  pendingPasswordChangedNotice = null
  return msg
}
