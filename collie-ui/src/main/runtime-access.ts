// Process-local lease populated only from a Supabase-verified desktop session.
let expiresAt = 0

export function setRuntimeAccess(expiry: number): void {
  expiresAt = expiry
}

export function canUseRuntime(): boolean {
  return Date.now() < expiresAt
}

export function requireRuntimeAccess(): void {
  if (!canUseRuntime()) throw new Error('Sign in to Collie to use the local runtime.')
}
