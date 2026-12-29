import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('./python', () => ({
  coreState: vi.fn(() => ({ state: 'running', port: 3818, token: '', error: '' })),
  onCoreReady: vi.fn(),
  expectedEngineSource: vi.fn(() => 'vendored'),
  ipcToken: 'test-token'
}))

const loadSecretsMock = vi.fn()
vi.mock('./secrets', () => ({
  loadSecrets: (...args: unknown[]) => loadSecretsMock(...args)
}))

import { setRuntimeAccess } from './runtime-access'
import { coreState, expectedEngineSource, onCoreReady } from './python'
import { currentEngine, commandWithCore, coreSend, onCoreEvent, pushStoredSecretsToCore, stopCoreBroker } from './core-client'

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  sent: string[] = []
  closed = false
  messageListeners: Array<(event: { data: string }) => void> = []

  constructor(_url: string, _protocols?: string[]) {
    FakeWebSocket.instances.push(this)
    // Simulate the connection succeeding on the next tick.
    queueMicrotask(() => {
      this.onopen?.()
    })
  }

  onmessage: ((event: { data: string }) => void) | null = null
  onopen: (() => void) | null = null
  onerror: (() => void) | null = null
  onclose: (() => void) | null = null

  addEventListener(type: string, listener: (event: { data: string }) => void): void {
    if (type === 'message') this.messageListeners.push(listener)
  }

  removeEventListener(): void {
    // noop
  }

  send(data: string): void {
    this.sent.push(data)
    // Auto-ack every command so the push completes.
    const frame = JSON.parse(data) as { id?: string }
    queueMicrotask(() => {
      this.onmessage?.({ data: JSON.stringify({ type: 'ok', id: frame.id, data: {} }) })
      for (const listener of this.messageListeners) {
        listener({ data: JSON.stringify({ type: 'ok', id: frame.id, data: {} }) })
      }
    })
  }

  close(): void {
    this.closed = true
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  setRuntimeAccess({ id: 'synthetic-owner', expiresAt: Date.now() + 60_000 })
  FakeWebSocket.instances = []
  ;(globalThis as { WebSocket: unknown }).WebSocket = FakeWebSocket
})

afterEach(() => setRuntimeAccess(null))

it('blocks both renderer and privileged commands after access expires', async () => {
  setRuntimeAccess({ id: 'expired-owner', expiresAt: Date.now() })
  await expect(coreSend({ type: 'get_status', id: 'locked' })).rejects.toThrow('Sign in')
  await expect(commandWithCore('get_settings', {})).rejects.toThrow('Sign in')
  loadSecretsMock.mockReturnValue({ openai: 'example-key' })
  await pushStoredSecretsToCore()
  expect(FakeWebSocket.instances).toHaveLength(0)
})

describe('core startup', () => {
  afterEach(() => {
    stopCoreBroker()
    vi.useRealTimers()
  })

  it('projects optional engine metadata and preserves legacy ready events', async () => {
    await coreSend({ type: 'get_status', id: 'hello' })
    const listener = vi.fn()
    const unsubscribe = onCoreEvent(listener)
    const ready = { type: 'ready', protocol: 1, phrase: 'Ready' }
    const engine = { source: 'vendored', version: '0.2.2', capabilities: ['temporary_chat', 'skills', 'subagents'] }
    const receive = (frame: object): void => {
      FakeWebSocket.instances[0].onmessage?.({ data: JSON.stringify(frame) })
    }
    try {
      receive({ ...ready, engine })
      expect(listener).toHaveBeenLastCalledWith({ ...ready, engine })
      vi.mocked(expectedEngineSource).mockReturnValueOnce('upstream')
      receive({ ...ready, engine: {
        source: 'upstream', version: '0.5.1', capabilities: ['skills', 'future_tool', 'skills'],
        diagnostics: 'private'
      } })
      expect(listener).toHaveBeenLastCalledWith({
        ...ready, engine: { source: 'upstream', version: '0.5.1', capabilities: ['skills'] }
      })
      receive(ready)
      expect(listener).toHaveBeenLastCalledWith(ready)
      receive({ ...ready, protocol: 2, engine })
      expect(listener).toHaveBeenLastCalledWith({ ...ready, protocol: 2, engineIncompatible: true })
      for (const invalid of [null, 'bad', { ...engine, version: 'bad' }, { ...engine, source: 'bad' },
        { ...engine, capabilities: ['skills', 42] }]) {
        listener.mockClear()
        receive({ ...ready, engine: invalid })
        expect(listener).toHaveBeenCalledExactlyOnceWith({ ...ready, engineIncompatible: true })
      }
    } finally {
      unsubscribe()
    }
  })

  it('scopes capabilities to the unlocked socket and blocks unsupported commands', async () => {
    await coreSend({ type: 'get_status', id: 'start' })
    const socket = FakeWebSocket.instances[0]
    const ready = { type: 'ready', protocol: 1, phrase: 'Ready' }
    const engine = { source: 'upstream', version: '0.5.1', capabilities: ['skills'] }
    const receive = (frame: object): void => socket.onmessage?.({ data: JSON.stringify(frame) })
    vi.mocked(expectedEngineSource).mockReturnValueOnce('upstream')
    receive(ready)
    expect(currentEngine()).toBe('incompatible')
    receive({ ...ready, engine })
    expect(currentEngine()).toBe('incompatible')
    vi.mocked(expectedEngineSource).mockReturnValueOnce('upstream')
    receive({ ...ready, engine: { ...engine, private: 'ignored' } })
    expect(currentEngine()).toEqual(engine)
    await coreSend({ type: 'list_skills', id: 'supported' })
    for (const type of ['temporary_open', 'create_subagent', 'run_routine_now', 'create_automation', 'chat']) {
      await expect(coreSend({ type, id: 'blocked', content: '/agent test' })).rejects.toThrow('unavailable')
    }
    expect(socket.sent).toHaveLength(2)
    receive({ ...ready, engine: null })
    expect(currentEngine()).toBe('incompatible')
    await expect(coreSend({ type: 'chat', id: 'bad' })).rejects.toThrow('unavailable')
    receive(ready)
    expect(currentEngine()).toBe('legacy')
    await coreSend({ type: 'temporary_open', id: 'old' })
    socket.onclose?.()
    expect(currentEngine()).toBe('waiting')
    await coreSend({ type: 'get_status', id: 'next' })
    receive({ ...ready, engine })
    expect(currentEngine()).toBe('waiting')
    setRuntimeAccess(null)
    expect(currentEngine).toThrow('Sign in')
  })

  it('shares a single connection after the core reports ready', async () => {
    vi.mocked(coreState).mockReturnValueOnce({ ...coreState(), state: 'starting' })
    const unsubscribe = vi.fn()
    vi.mocked(onCoreReady).mockReturnValueOnce(unsubscribe)
    const requests = ['one', 'two'].map(id => coreSend({ type: 'get_status', id }))
    expect(FakeWebSocket.instances).toHaveLength(0)
    vi.mocked(onCoreReady).mock.calls[0][0]()
    await Promise.all(requests)
    expect(unsubscribe).toHaveBeenCalledOnce()
    expect(FakeWebSocket.instances).toHaveLength(1)
    expect(FakeWebSocket.instances[0].sent).toHaveLength(2)
  })

  it.each(['lock', 'timeout'])('clears the pending startup on %s', async (reason) => {
    vi.useFakeTimers()
    vi.mocked(coreState).mockReturnValueOnce({ ...coreState(), state: 'stopped' })
    const unsubscribe = vi.fn()
    vi.mocked(onCoreReady).mockReturnValueOnce(unsubscribe)
    const request = coreSend({ type: 'get_status', id: 'pending' })
    if (reason === 'lock') stopCoreBroker()
    else vi.advanceTimersByTime(5000)
    await expect(request).rejects.toThrow(reason === 'lock' ? /closed/ : /timed out/)
    expect(unsubscribe).toHaveBeenCalledOnce()
    expect(FakeWebSocket.instances).toHaveLength(0)
  })
})

describe('pushStoredSecretsToCore', () => {
  it('pushes provider keys as set_api_key frames and closes the socket', async () => {
    loadSecretsMock.mockReturnValue({ deepseek: 'sk-ds-1', openai: 'sk-openai-1' })
    await pushStoredSecretsToCore()
    expect(FakeWebSocket.instances).toHaveLength(1)
    const ws = FakeWebSocket.instances[0]
    const frames = ws.sent.map((raw) => JSON.parse(raw))
    expect(frames.map((f) => f.type)).toEqual(['set_api_key', 'set_api_key'])
    expect(frames[0]).toMatchObject({ provider: 'deepseek', key: 'sk-ds-1' })
    expect(frames[1]).toMatchObject({ provider: 'openai', key: 'sk-openai-1' })
    expect(ws.closed).toBe(true)
  })

  it('routes messenger: prefixed entries to set_messenger_secret', async () => {
    loadSecretsMock.mockReturnValue({ 'messenger:telegram:token': 'bot-123:abc' })
    await pushStoredSecretsToCore()
    const ws = FakeWebSocket.instances[0]
    const frames = ws.sent.map((raw) => JSON.parse(raw))
    expect(frames).toHaveLength(1)
    expect(frames[0]).toMatchObject({
      type: 'set_messenger_secret',
      messenger: 'telegram',
      key: 'token',
      value: 'bot-123:abc'
    })
  })

  it('opens no socket when there are no stored secrets', async () => {
    loadSecretsMock.mockReturnValue({})
    await pushStoredSecretsToCore()
    expect(FakeWebSocket.instances).toHaveLength(0)
  })

  it('skips a second push while one is in flight (one-shot guard)', async () => {
    loadSecretsMock.mockReturnValue({ deepseek: 'sk-ds-1' })
    const first = pushStoredSecretsToCore()
    await pushStoredSecretsToCore() // should no-op
    await first
    expect(FakeWebSocket.instances).toHaveLength(1)
  })

  it('never throws when the core connection fails — degrades gracefully', async () => {
    loadSecretsMock.mockReturnValue({ deepseek: 'sk-ds-1' })
    const Original = FakeWebSocket
    class FailingWebSocket extends Original {
      override onopen: (() => void) | null = null
      constructor(url: string, protocols?: string[]) {
        super(url, protocols)
        queueMicrotask(() => {
          this.onerror?.()
        })
      }
    }
    ;(globalThis as { WebSocket: unknown }).WebSocket = FailingWebSocket
    await expect(pushStoredSecretsToCore()).resolves.toBeUndefined()
  })
})

describe('connector credential isolation', () => {
  it('rejects secret-bearing connector commands from the generic renderer relay', async () => {
    await expect(
      coreSend({
        type: 'begin_definition_auth',
        id: 'unsafe-secret',
        definition_id: 'def_1',
        secret: { token: 'must-not-cross' }
      })
    ).rejects.toThrow(/protected bridge/)
    await expect(
      coreSend({ type: 'preview_connector_import', id: 'unsafe-import', source: '{}' })
    ).rejects.toThrow(/protected bridge/)
    expect(FakeWebSocket.instances).toHaveLength(0)
  })
})

describe('browser picker isolation', () => {
  it.each([
    { operation: 'upload' },
    { operation: 'download' },
    { operation: 'observe', file_path: 'C:/private.txt' }
  ])('rejects renderer-authored transfers and paths: %j', async (command) => {
    await expect(coreSend({ type: 'browser_action', id: 'unsafe-browser', command }))
      .rejects.toThrow(/picker/)
    expect(FakeWebSocket.instances).toHaveLength(0)
  })
})
