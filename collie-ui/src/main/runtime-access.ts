import type { VerifiedAccount } from './account-auth'

// Keep only the identity and expiry from the verified session. Never retain
// the access token or publish identity through the renderer's coreState.
type RuntimeLease = Pick<VerifiedAccount, 'id' | 'expiresAt'>
let lease: RuntimeLease | null = null

export function setRuntimeAccess(account: RuntimeLease | null): void {
  lease = account && account.id.trim() && account.id === account.id.trim() &&
    !account.id.includes('\0') && Number.isFinite(account.expiresAt) && account.expiresAt > Date.now()
    ? { id: account.id, expiresAt: account.expiresAt }
    : null
}

export function runtimeAccountId(): string | null {
  return lease && Date.now() < lease.expiresAt ? lease.id : null
}

export function canUseRuntime(): boolean {
  return runtimeAccountId() !== null
}

export function requireRuntimeAccess(): void {
  if (!canUseRuntime()) throw new Error('Sign in to Collie to use the local runtime.')
}
