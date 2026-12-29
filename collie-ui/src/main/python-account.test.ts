import { mkdtempSync, realpathSync, rmSync } from 'fs'
import { tmpdir } from 'os'
import { join } from 'path'
import { configurePreview } from './preview-profile'
import { EventEmitter } from 'events'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { coreState, spawnCore, stopCore } from './python'
import { runtimeAccountId, setRuntimeAccess } from './runtime-access'

const mocks = vi.hoisted(() => ({
  spawn: vi.fn(),
  port: vi.fn(async () => 43123)
}))
vi.mock('child_process', () => ({ spawn: mocks.spawn }))
vi.mock('./secrets', () => ({ resetSecretsConsumption: vi.fn() }))
vi.mock('./keychain-server', () => ({ keychainAddress: () => null }))
vi.mock('./process-tree', () => ({ terminateProcessTree: vi.fn() }))
vi.mock('./core-port', () => ({ freeLoopbackPort: mocks.port, resolveCorePort: mocks.port }))
vi.mock('./python-environment', async (original) => ({
  ...await original<typeof import('./python-environment')>(),
  inspectDevPythonEnvironment: () => ({ python: 'synthetic-python', error: '' })
}))

let fixture: string
let previewRoot: string

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubEnv('COLLIE_ACCOUNT_ID', 'untrusted-shell')
  vi.stubEnv('COLLIE_DEVICE_ID', 'untrusted-device')
  fixture = realpathSync.native(mkdtempSync(join(tmpdir(), 'collie-owner-')))
  const env: NodeJS.ProcessEnv = {}
  const preview = configurePreview({
    isPackaged: false,
    getPath: name => name === 'appData' ? fixture : join(fixture, 'installed'),
    setPath: vi.fn()
  }, env, join(fixture, 'original'))!
  previewRoot = preview.root
  for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value)
  mocks.spawn.mockReset().mockImplementation(() => Object.assign(new EventEmitter(), { stdout: new EventEmitter() }))
})

afterEach(async () => {
  setRuntimeAccess(null)
  await stopCore()
  vi.unstubAllEnvs()
  rmSync(fixture, { recursive: true, force: true })
  vi.useRealTimers()
})

it('never opens a preview core from inherited, invalid or expired identity', async () => {
  await spawnCore(true)
  for (const id of ['', ' ', 'invalid\0id']) {
    setRuntimeAccess({ id, expiresAt: Date.now() + 1000 })
    await spawnCore(true)
  }
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 1000 })
  vi.advanceTimersByTime(1000)
  expect(runtimeAccountId()).toBeNull()
  await spawnCore(true)
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('passes only the verified owner at startup and on automatic restart', async () => {
  const account = { id: 'verified-owner', expiresAt: Date.now() + 60000, accessToken: 'synthetic-only' }
  setRuntimeAccess(account)
  await spawnCore(true)
  mocks.spawn.mock.results[0].value.emit('exit', 1)
  await vi.advanceTimersByTimeAsync(3000)
  expect(mocks.spawn).toHaveBeenCalledTimes(2)
  for (const [, args, options] of mocks.spawn.mock.calls) {
    expect(options.env.COLLIE_ACCOUNT_ID).toBe(account.id)
    expect(options.env.COLLIE_DEVICE_ID).toBeUndefined()
    expect(options.env.COLLIE_PREVIEW_ROOT).toBe(previewRoot)
    expect(options.env.COLLIE_HOME).toBe(join(previewRoot, 'core'))
    expect(options.env.COLLIE_ELECTRON_USER_DATA).toBe(join(previewRoot, 'electron'))
    expect(options.env.COLLIE_PRODUCT_METRICS).toBe('0')
    expect(Object.values(options.env).includes(account.accessToken)).toBe(false)
    expect(args).not.toContain(account.id)
  }
  expect(process.env.COLLIE_ACCOUNT_ID).toBe('untrusted-shell')
  expect(JSON.stringify(coreState())).not.toContain(account.id)
})

it('refuses a missing or changed preview layout before spawning Python', async () => {
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 60000 })
  vi.stubEnv('COLLIE_PREVIEW_ROOT', undefined)
  await spawnCore(true)
  vi.stubEnv('COLLIE_PREVIEW_ROOT', previewRoot)
  vi.stubEnv('COLLIE_HOME', join(fixture, 'original'))
  await spawnCore(true)
  expect(coreState().state).toBe('failed')
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('cancels startup if ownership changes while acquiring a port', async () => {
  setRuntimeAccess({ id: 'first', expiresAt: Date.now() + 60000 })
  const launching = spawnCore(true)
  setRuntimeAccess({ id: 'second', expiresAt: Date.now() + 60000 })
  await launching
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('ignores delayed readiness and exit from a previous account after restart', async () => {
  setRuntimeAccess({ id: 'first', expiresAt: Date.now() + 60000 })
  await spawnCore(true)
  const previous = mocks.spawn.mock.results[0].value
  setRuntimeAccess(null)
  await stopCore()
  setRuntimeAccess({ id: 'second', expiresAt: Date.now() + 60000 })
  await spawnCore(true)
  previous.stdout.emit('data', 'COLLIE_READY {"port":12345}\n')
  previous.emit('exit', 1)
  expect(coreState()).toMatchObject({ state: 'starting', port: 43123 })
  expect(mocks.spawn.mock.calls[1][2].env.COLLIE_ACCOUNT_ID).toBe('second')
})

it('drops the pending restart on sign-out', async () => {
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 60000 })
  await spawnCore(true)
  mocks.spawn.mock.results[0].value.emit('exit', 1)
  setRuntimeAccess(null)
  await vi.advanceTimersByTimeAsync(3000)
  expect(mocks.spawn).toHaveBeenCalledOnce()
})
