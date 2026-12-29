import { app, clipboard, safeStorage } from 'electron'
import { randomUUID } from 'crypto'
import { readFileSync, rmSync, writeFileSync } from 'fs'
import { join } from 'path'
import { secureStorageAvailable } from './secrets'
import { getVerifiedAccount } from './account-auth'
import { collaborationBackend } from './collaboration'
import type { InvitePreview } from '../shared/collaboration'

const prefix = 'collie://join/'
const validToken = (value: unknown): value is string =>
  typeof value === 'string' && /^[a-f0-9]{64}$/.test(value)

export function inviteToken(value: unknown): string | null {
  if (typeof value !== 'string' || !value.startsWith(prefix)) return null
  const token = value.slice(prefix.length)
  return validToken(token) ? token : null
}

const pendingPath = (): string => join(app.getPath('userData'), 'pending-invite.bin')
type Pending = { token: string; id: string; until: number }
let pending: Pending | null = null
let review: { id: string; account: string; revision: number; receipt: string } | null = null

function clear(): void {
  pending = review = null
  try { rmSync(pendingPath(), { force: true }) } catch { /* expires independently */ }
}

export function stageInvite(value: unknown): boolean {
  const token = inviteToken(value)
  if (!token) return false
  clear()
  pending = { token, id: randomUUID(), until: Date.now() + 86400000 }
  try {
    if (secureStorageAvailable())
      writeFileSync(pendingPath(), safeStorage.encryptString(JSON.stringify(pending)), { mode: 0o600 })
  } catch { /* Keep it in memory when the keychain is unavailable. */ }
  return true
}

export function pendingInvite(): string | null {
  if (!pending) {
    if (!secureStorageAvailable()) return null
    try {
      const saved = JSON.parse(safeStorage.decryptString(readFileSync(pendingPath())))
      if (validToken(saved.token) && typeof saved.id === 'string' && Number.isFinite(saved.until))
        pending = saved
    } catch { return null }
  }
  if (pending && pending.until <= Date.now()) clear()
  return pending?.id ?? null
}

export function dismissInvite(id: unknown): void {
  if (id && id === pendingInvite()) clear()
}

function consent(revision: unknown, accepted: unknown): Record<string, unknown> {
  if (!Number.isSafeInteger(revision) || accepted !== true) throw new Error('Review the audience first.')
  return { audience_consent: true, audience_policy_version: 1, membership_revision: revision }
}

async function request(action: string, payload: Record<string, unknown>, access?: string) {
  try {
    return await collaborationBackend(action, payload, access)
  } catch (error) {
    const reason = error instanceof Error ? error.message : ''
    if (reason === 'EXTERNAL_AUDIENCE') throw new Error('Links are unavailable for Slack conversations.')
    if (reason === 'LINK_UNAVAILABLE') throw new Error('This link expired, was replaced or is no longer available. Ask for a new link.')
    if (reason === 'QUOTA_EXCEEDED') throw new Error('This conversation is full.')
    if (reason === 'ROLLOUT_DISABLED') throw new Error('Sharing is not enabled for this account or organization.')
    if (reason === 'AUDIENCE_CONSENT_REQUIRED') throw new Error('Review the current audience again. All participants must agree to sharing history.')
    throw new Error('Could not check this invitation. Check your connection and try again.')
  }
}

export async function copyInvite(session: string, revision: unknown, accepted: unknown): Promise<string> {
  const result = await request('create_link', { session_id: session, ...consent(revision, accepted) })
  if (!validToken(result.token) || typeof result.expires_at !== 'string') throw new Error('Could not create an invitation.')
  clipboard.writeText(prefix + result.token)
  return result.expires_at
}

export async function revokeInvite(session: string): Promise<void> {
  await request('revoke_link', { session_id: session })
}

export async function previewInvite(id: unknown): Promise<InvitePreview> {
  if (!id || pendingInvite() !== id || !pending) throw new Error('Open the invitation again.')
  const account = await getVerifiedAccount()
  if (pending?.id !== id) throw new Error('Invitation changed.')
  const result = await request('preview_link', { token: pending.token }, account.accessToken)
  if (pending?.id !== id || typeof result.session_id !== 'string') throw new Error('Invitation changed.')
  if (result.already_joined === true) return { joined: true, sessionId: result.session_id }
  if (result.audience_policy_version !== 1 || typeof result.membership_revision !== 'number' ||
    typeof result.participants !== 'number' || typeof result.expires_at !== 'string')
    throw new Error('Update Collie to review this invitation.')
  review = { id: pending.id, account: account.id, revision: result.membership_revision, receipt: randomUUID() }
  return { joined: false, receipt: review.receipt, participants: result.participants, expires: result.expires_at }
}

export async function joinInvite(receipt: unknown, accepted: unknown): Promise<string> {
  const account = await getVerifiedAccount()
  const id = pendingInvite()
  if (!review || review.receipt !== receipt || review.account !== account.id ||
      id !== review.id || !pending) throw new Error('Review this invitation again.')
  const result = await request('join_link', {
    token: pending.token, ...consent(review.revision, accepted)
  }, account.accessToken)
  if (typeof result.session_id !== 'string') throw new Error('Try opening this invitation again.')
  return result.session_id
}
