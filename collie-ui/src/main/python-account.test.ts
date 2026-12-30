import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'fs'
import { tmpdir } from 'os'
import { join } from 'path'
import { configurePreview } from './preview-profile'
import { EventEmitter } from 'events'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { coreState, onCoreReady, spawnCore, stopCore } from './python'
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
  configureWindowsNode: vi.fn(async () => {}),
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

it('starts bundled Python only after verification and preserves the installed home', async () => {
  for (const key of ['COLLIE_HOME', 'COLLIE_ELECTRON_USER_DATA', 'COLLIE_PREVIEW_ROOT',
    'COLLIE_AUTHENTICATED_PILOT']) vi.stubEnv(key, undefined)
  vi.stubEnv('HOME', fixture)
  vi.stubEnv('USERPROFILE', fixture)
  const bundled = join(fixture, 'collie-core', 'python')
  mkdirSync(bundled, { recursive: true })
  const python = join(bundled, 'python.exe')
  writeFileSync(python, 'synthetic')
  const original = Object.getOwnPropertyDescriptor(process, 'resourcesPath')
  Object.defineProperty(process, 'resourcesPath', { configurable: true, value: fixture })
  try {
    await spawnCore(false, null)
    expect(mocks.spawn).not.toHaveBeenCalled()
    setRuntimeAccess({ id: 'verified-owner', expiresAt: Date.now() + 60000 })
    await spawnCore(true, null)
    expect(mocks.spawn).not.toHaveBeenCalled()
    await spawnCore(false, null)
    expect(mocks.spawn).toHaveBeenCalledOnce()
    const [executable, , options] = mocks.spawn.mock.calls[0]
    expect(executable).toBe(python)
    expect(options.cwd).toBe(join(fixture, 'collie-core'))
    expect(options.env.COLLIE_ACCOUNT_ID).toBe('verified-owner')
    expect(options.env.COLLIE_HOME).toBeUndefined()
    expect(options.env.COLLIE_ELECTRON_USER_DATA).toBeUndefined()
    expect(options.env.COLLIE_PREVIEW_ROOT).toBeUndefined()
    expect(options.env.HOME).toBe(fixture)
    expect(options.env.USERPROFILE).toBe(fixture)
    expect(options.env.COLLIE_PRODUCT_METRICS).toBe('1')
  } finally {
    if (original) Object.defineProperty(process, 'resourcesPath', original)
    else Reflect.deleteProperty(process, 'resourcesPath')
  }
})

it.each([
  ["I couldn't verify your chat history.", 'Do not downgrade'],
  ['This profile may contain new chats.', 'Do not downgrade'],
  ['This profile was rolled back.', 'contact support'],
  ['This profile is already open.', 'Close the other Collie window']
])('stops retries for a profile failure and limits diagnostics: %s', async (error, advice) => {
  setRuntimeAccess({ id: 'verified-owner', expiresAt: Date.now() + 60000 })
  await spawnCore(true, previewRoot)
  const child = mocks.spawn.mock.results[0].value
  child.stdout.emit('data', Buffer.from('COLLIE_FATAL ' + error + ' private-detail\n'))
  child.emit('exit', 1)
  await vi.advanceTimersByTimeAsync(30000)
  expect(mocks.spawn).toHaveBeenCalledOnce()
  expect(coreState().state).toBe('failed')
  expect(coreState().error).toContain(advice)
  expect(coreState().error).not.toContain('private-detail')
})

it('drains a split profile failure after exit before deciding to restart', async () => {
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 60000 })
  await spawnCore(true, previewRoot)
  const child = mocks.spawn.mock.results[0].value
  child.stdout.emit('data', 'COLLIE_FATAL This profile is already ')
  child.emit('exit', 1)
  child.stdout.emit('data', 'open. private-detail')
  child.emit('close', 1)
  expect(coreState().error).toContain('Close the other Collie window')
  expect(coreState().error).not.toContain('private-detail')
  await vi.advanceTimersByTimeAsync(30000)
  expect(mocks.spawn).toHaveBeenCalledOnce()
})

it('never connects the broker to a dead core when flushing trailing output', async () => {
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 60000 })
  const ready = vi.fn()
  const unsubscribe = onCoreReady(ready)
  try {
    await spawnCore(true, previewRoot)
    const child = mocks.spawn.mock.results[0].value
    child.stdout.emit('data', 'COLLIE_READY {"port":12345}')
    child.emit('exit', 0)
    child.emit('close', 0)
    expect(ready).not.toHaveBeenCalled()
    expect(coreState()).toMatchObject({ state: 'failed', port: 43123 })
  } finally {
    unsubscribe()
  }
})

it('never opens a preview core from inherited, invalid or expired identity', async () => {
  await spawnCore(true, previewRoot)
  for (const id of ['', ' ', 'invalid\0id']) {
    setRuntimeAccess({ id, expiresAt: Date.now() + 1000 })
    await spawnCore(true, previewRoot)
  }
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 1000 })
  vi.advanceTimersByTime(1000)
  expect(runtimeAccountId()).toBeNull()
  await spawnCore(true, previewRoot)
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('passes only the verified owner at startup and on automatic restart', async () => {
  const account = { id: 'verified-owner', expiresAt: Date.now() + 60000, accessToken: 'synthetic-only' }
  setRuntimeAccess(account)
  await spawnCore(true, previewRoot)
  const child = mocks.spawn.mock.results[0].value
  child.emit('exit', 1)
  child.emit('close', 1)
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
  await spawnCore(true, previewRoot)
  vi.stubEnv('COLLIE_PREVIEW_ROOT', previewRoot)
  vi.stubEnv('COLLIE_HOME', join(fixture, 'original'))
  await spawnCore(true, previewRoot)
  expect(coreState().state).toBe('failed')
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('cancels startup if ownership changes while acquiring a port', async () => {
  setRuntimeAccess({ id: 'first', expiresAt: Date.now() + 60000 })
  const launching = spawnCore(true, previewRoot)
  setRuntimeAccess({ id: 'second', expiresAt: Date.now() + 60000 })
  await launching
  expect(mocks.spawn).not.toHaveBeenCalled()
})

it('ignores delayed readiness and exit from a previous account after restart', async () => {
  setRuntimeAccess({ id: 'first', expiresAt: Date.now() + 60000 })
  await spawnCore(true, previewRoot)
  const previous = mocks.spawn.mock.results[0].value
  setRuntimeAccess(null)
  await stopCore()
  setRuntimeAccess({ id: 'second', expiresAt: Date.now() + 60000 })
  await spawnCore(true, previewRoot)
  previous.stdout.emit('data', 'COLLIE_READY {"port":12345}\n')
  previous.emit('exit', 1)
  expect(coreState()).toMatchObject({ state: 'starting', port: 43123 })
  expect(mocks.spawn.mock.calls[1][2].env.COLLIE_ACCOUNT_ID).toBe('second')
})

it('drops the pending restart on sign-out', async () => {
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 60000 })
  await spawnCore(true, previewRoot)
  const child = mocks.spawn.mock.results[0].value
  child.emit('exit', 1)
  child.emit('close', 1)
  setRuntimeAccess(null)
  await vi.advanceTimersByTimeAsync(3000)
  expect(mocks.spawn).toHaveBeenCalledOnce()
})

it('restarts once if an inherited pipe stays open and ignores its delayed close', async () => {
  // Start outside the rolling crash window of the other tests.
  vi.advanceTimersByTime(6 * 60 * 1000)
  setRuntimeAccess({ id: 'owner', expiresAt: Date.now() + 60000 })
  await spawnCore(true, previewRoot)
  const child = mocks.spawn.mock.results[0].value
  child.emit('exit', 1)
  expect(coreState().state).toBe('failed')
  await vi.advanceTimersByTimeAsync(4000)
  expect(mocks.spawn).toHaveBeenCalledTimes(2)
  child.emit('close', 1)
  await vi.advanceTimersByTimeAsync(4000)
  expect(coreState().state).toBe('starting')
  expect(mocks.spawn).toHaveBeenCalledTimes(2)
})
