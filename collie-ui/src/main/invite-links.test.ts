import { mkdtempSync, rmSync } from 'fs'
import { tmpdir } from 'os'
import { join } from 'path'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const state = vi.hoisted(() => ({
  dir: '', account: 'owner', clipboard: vi.fn(), rpc: vi.fn()
}))
vi.mock('electron', () => ({
  app: { getPath: () => state.dir },
  clipboard: { writeText: state.clipboard },
  safeStorage: {
    isEncryptionAvailable: () => true,
    getSelectedStorageBackend: () => 'gnome_libsecret',
    encryptString: (value: string) => Buffer.from(value),
    decryptString: (value: Buffer) => value.toString()
  }
}))
vi.mock('./account-auth', () => ({
  getVerifiedAccount: async () => ({ id: state.account, accessToken: state.account })
}))
vi.mock('./collaboration', () => ({ collaborationBackend: state.rpc }))

beforeEach(() => {
  state.dir = mkdtempSync(join(tmpdir(), 'invite-test-'))
  state.account = 'owner'
  vi.resetModules()
  vi.resetAllMocks()
})
afterEach(() => rmSync(state.dir, { recursive: true, force: true }))

it('hands off a single strict link between clients and binds consent to account and audience', async () => {
  const owner = await import('./invite-links')
  const token = 'a'.repeat(64)
  state.rpc.mockResolvedValueOnce({ token, expires_at: 'tomorrow' })
  await expect(owner.copyInvite('room', 3, false)).rejects.toThrow()
  expect(state.rpc).not.toHaveBeenCalled()
  await owner.copyInvite('room', 3, true)
  const url = state.clipboard.mock.calls[0][0]
  expect(url).toBe('collie://join/' + token)
  vi.resetModules()
  const recipient = await import('./invite-links')
  for (const bad of [null, url + '?x', url + '#', url + '/', url.toUpperCase(), ' ' + url,
    url.replace('join', 'join@other'), url.replace('join', 'join:80'), url.slice(1)]) {
    expect(recipient.stageInvite(bad)).toBe(false)
  }
  expect(recipient.stageInvite(url)).toBe(true)
  const id = recipient.pendingInvite()
  expect(id).not.toContain(token)
  vi.resetModules()
  const reopened = await import('./invite-links')
  expect(reopened.pendingInvite()).toBe(id)
  state.account = 'recipient'
  state.rpc.mockResolvedValueOnce({ session_id: 'room', audience_policy_version: 1,
    membership_revision: 3, participants: 1, expires_at: 'tomorrow' })
  const preview = await reopened.previewInvite(id)
  if (preview.joined) throw new Error('Expected consent')
  expect(JSON.stringify(preview)).not.toContain(token)
  await expect(reopened.joinInvite(preview.receipt, false)).rejects.toThrow()
  state.account = 'other'
  await expect(reopened.joinInvite(preview.receipt, true)).rejects.toThrow()
  expect(state.rpc).toHaveBeenCalledTimes(2)
  state.account = 'recipient'
  state.rpc.mockResolvedValueOnce({ session_id: 'room' })
  expect(await reopened.joinInvite(preview.receipt, true)).toBe('room')
  expect(state.rpc).toHaveBeenLastCalledWith('join_link', {
    token, audience_consent: true, membership_revision: 3, audience_policy_version: 1
  }, 'recipient')
  reopened.dismissInvite(id)
  expect(reopened.pendingInvite()).toBeNull()
})

it('invalidates stale previews on replacement and never echoes backend errors', async () => {
  const client = await import('./invite-links')
  const url = 'collie://join/' + 'b'.repeat(64)
  client.stageInvite(url)
  const id = client.pendingInvite()
  state.rpc.mockRejectedValueOnce(new Error(url))
  await expect(client.previewInvite(id)).rejects.toThrow('Could not check')
  client.stageInvite(url)
  client.dismissInvite(id)
  expect(client.pendingInvite()).not.toBe(id)
  await expect(client.previewInvite(id)).rejects.toThrow()
})
