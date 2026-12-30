// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { CollieEvent } from './lib/ipc'
import { setEngine } from './lib/engine'
import App from './App'

const bridge = vi.hoisted(() => {
  const listeners = new Set<(event: CollieEvent) => void>()
  return {
    listeners,
    client: {
      applyEndpoint: vi.fn(),
      connect: vi.fn(),
      disconnect: vi.fn(),
      connected: true,
      getStatus: vi.fn(),
      configure: vi.fn(),
      setMessenger: vi.fn(async () => undefined),
      on: (listener: (event: CollieEvent) => void) => {
        listeners.add(listener)
        return () => listeners.delete(listener)
      },
      listConversations: async () => ({ conversations: [] }),
      listCommands: async () => ({ commands: [], agents: [], skills: [] }),
      listPendingApprovals: async () => ({ approvals: [] }),
      getSettings: async () => ({ settings: {} }),
      detectLocalModels: async () => ({ available: false, models: [] }),
      getProviderCatalogue: async () => ({ providers: [] }),
      authStatus: async () => ({ signed_in: false }),
      chat: vi.fn()
    },
    desktopAccess: vi.fn(),
    accessListeners: new Set<(allowed: boolean) => void>(),
    startSignIn: vi.fn(),
    signOut: vi.fn(),
    secretCount: vi.fn()
  }
})

vi.mock('./lib/ipc', () => ({ collieClient: bridge.client }))
vi.mock('./lib/theme', async (importOriginal) => ({
  ...await importOriginal<typeof import('./lib/theme')>(),
  initTheme: () => undefined
}))
vi.mock('./components/CollieFace', () => ({ default: () => null }))
vi.mock('./components/InteractiveColliePortrait', () => ({ default: () => null }))
vi.mock('./components/MessageList', () => ({ default: () => null }))
let container: HTMLDivElement
let root: Root

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  localStorage.clear()
  sessionStorage.clear()
  vi.clearAllMocks()
  bridge.client.connect.mockImplementation(() => setEngine('legacy'))
  bridge.client.disconnect.mockImplementation(() => setEngine('waiting'))
  bridge.client.getStatus.mockResolvedValue({ configured: false })
  bridge.desktopAccess.mockResolvedValue(false)
  bridge.secretCount.mockResolvedValue(0)
  vi.stubGlobal('account', {
    desktopAccess: bridge.desktopAccess,
    onDesktopAccessChanged: (listener: (allowed: boolean) => void) => {
      bridge.accessListeners.add(listener)
      return () => bridge.accessListeners.delete(listener)
    },
    startSignIn: bridge.startSignIn,
    signOut: bridge.signOut
  })
  vi.stubGlobal('collie', {
    storedSecretCount: bridge.secretCount,
    pickAttachments: vi.fn().mockResolvedValue([{
      name: 'sample.txt', mime: 'text/plain', size: 4, data_url: 'data:text/plain;base64,dGVzdA=='
    }]),
    petCommand: vi.fn(),
    updateActiveWork: vi.fn(),
    setDesktopMenu: vi.fn().mockResolvedValue(undefined)
  })
  container = document.createElement('div')
  document.body.append(container)
  root = createRoot(container)
})

afterEach(async () => {
  await act(async () => root.unmount())
  container.remove()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

async function launch(): Promise<void> {
  await act(async () => root.render(<App />))
  await act(async () => vi.dynamicImportSettled())
}

async function click(label: string): Promise<void> {
  const button = [...container.querySelectorAll('button')].find(
    (item) => item.textContent?.trim() === label || item.getAttribute('aria-label') === label
  )
  expect(button, label).toBeDefined()
  await act(async () => button!.click())
}

async function typeMessage(message: string): Promise<void> {
  const composer = container.querySelector('textarea')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(composer, message)
    composer.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

async function publishAccess(allowed: boolean): Promise<void> {
  await act(async () => {
    for (const listener of bridge.accessListeners) listener(allowed)
  })
}

describe('desktop account onboarding', () => {
  it('routes a pending link to review only after the desktop sign-in gate opens', async () => {
    sessionStorage.setItem('collie.ui-ux-preview', '1')
    Element.prototype.scrollIntoView = vi.fn()
    const previewInvite = vi.fn().mockResolvedValue({ joined: false, participants: 1, receipt: 'receipt', expires: '2030-01-01' })
    const joinInvite = vi.fn()
    Object.assign(window.account, {
      pendingInvite: vi.fn().mockResolvedValue('ref'),
      collaboration: {
        bootstrap: async () => ({ account: { id: 'viewer' }, sessions: [] }),
        listPrivateDrafts: async () => [], listLocalArchives: async () => [],
        notifications: async () => ({ notifications: [], next_cursor: 0 }), previewInvite, joinInvite
      }
    })
    await launch()
    expect(previewInvite).not.toHaveBeenCalled()
    await publishAccess(true)
    // ChatScreen mounts after access, then starts loading SharedWorkspace.
    await act(async () => vi.dynamicImportSettled())
    await act(async () => vi.dynamicImportSettled())
    expect(previewInvite).toHaveBeenCalledWith('ref')
    expect(container.textContent).toContain('Conversation invitation')
    expect(joinInvite).not.toHaveBeenCalled()
  })

  it('blocks an upgraded guest even when the profile already has a model', async () => {
    localStorage.setItem('collie.guest-onboarding.v1', 'done')
    localStorage.setItem('collie.account-onboarding.v1', 'done')
    sessionStorage.setItem('collie.ui-ux-preview', '1')
    bridge.client.getStatus.mockResolvedValue({ configured: true })
    await launch()
    expect(container.textContent).toContain('Sign in to Collie')
    expect(container.textContent).not.toContain('New conversation')
    expect(bridge.client.getStatus).not.toHaveBeenCalled()
    expect(bridge.client.connect).not.toHaveBeenCalled()
  })

  it('rechecks the engine on retry before offering any model setup', async () => {
    bridge.desktopAccess.mockResolvedValue(true)
    bridge.client.getStatus.mockRejectedValue(new Error('Unavailable'))
    bridge.client.connected = false
    vi.useFakeTimers()
    try {
      await act(async () => root.render(<App />))
      await act(async () => vi.advanceTimersByTimeAsync(60_000))
      expect(container.textContent).toContain('Try again')
      const attempts = bridge.client.getStatus.mock.calls.length
      await click('Try again')
      expect(bridge.client.getStatus).toHaveBeenCalledTimes(attempts + 1)
      expect(container.textContent).not.toContain('Welcome to Collie')
      bridge.client.connected = true
      await act(async () => vi.advanceTimersByTimeAsync(60_000))
      expect(container.textContent).toContain('Try again')
      bridge.client.getStatus.mockResolvedValue({ configured: false })
      await click('Try again')
      expect(container.textContent).toContain('Welcome to Collie')
    } finally {
      bridge.client.connected = true
      vi.useRealTimers()
    }
  })

  it('shows migration help immediately without exposing raw errors or offering setup', async () => {
    bridge.desktopAccess.mockResolvedValue(true)
    bridge.client.getStatus.mockRejectedValueOnce(new Error('Unavailable'))
    window.collie.coreState = vi.fn().mockResolvedValue({
      state: 'failed', error: "I couldn't verify your chat history. private-detail"
    })
    await launch()
    expect(bridge.client.getStatus).toHaveBeenCalledOnce()
    expect(container.textContent).toContain('Do not downgrade')
    expect(container.textContent).not.toContain('private-detail')
    expect(container.textContent).not.toContain('Try again')
    expect(container.textContent).not.toContain('Welcome to Collie')
    await publishAccess(false)
    expect(container.textContent).toContain('Sign in to Collie')
  })

  it('opens model setup after sign-in and restores the root gate when access ends', async () => {
    await launch()
    await publishAccess(true)
    expect(container.textContent).toContain('Welcome to Collie')
    expect(container.textContent).not.toContain('Set up a model later')
    await publishAccess(false)
    expect(container.textContent).toContain('Sign in to Collie')
    expect(container.textContent).not.toContain('Welcome to Collie')
    expect(bridge.client.disconnect).toHaveBeenCalled()
  })

  it('lets a user switch accounts before connecting a model', async () => {
    bridge.desktopAccess.mockResolvedValue(true)
    bridge.signOut.mockImplementationOnce(async () => {
      for (const listener of bridge.accessListeners) listener(false)
    })
    await launch()
    await click('Sign out of Collie')
    expect(bridge.signOut).toHaveBeenCalledOnce()
    expect(container.querySelector('h1')?.textContent).toBe('Sign in to Collie')
  })

  async function openSignedInChatWithoutModel(): Promise<void> {
    bridge.desktopAccess.mockResolvedValue(true)
    sessionStorage.setItem('collie.ui-ux-preview', '1')
    await launch()
  }

  it('explains unavailable AI replies and opens model settings only when requested', async () => {
    await openSignedInChatWithoutModel()
    await typeMessage('Hello')
    await click('Send message')
    expect(bridge.client.chat).not.toHaveBeenCalled()
    expect(container.textContent).toContain('Connect a model to get AI replies.')
    expect(container.textContent).not.toContain('Welcome to Collie')
    expect(bridge.startSignIn).not.toHaveBeenCalled()

    await typeMessage('/help')
    await click('Send message')
    expect(bridge.client.chat).toHaveBeenCalledWith(null, '/help', [], expect.anything(), undefined, expect.anything())

    await click('Open model settings')
    expect(container.querySelector('h1')?.textContent).toContain('Settings')
    expect(container.querySelector('h2')?.textContent).toBe('Models & API keys')
    expect(container.textContent).not.toContain('Sign in to Collie')
  })

  it('keeps an unsent message and attachment through the model settings round trip', async () => {
    await openSignedInChatWithoutModel()
    await typeMessage('Keep this first message')
    await click('Attach files')
    expect(container.textContent).toContain('sample.txt')
    await click('Send message')
    expect(bridge.client.chat).not.toHaveBeenCalled()
    await click('Open model settings')
    expect(container.querySelector('h2')?.textContent).toBe('Models & API keys')
    bridge.client.getStatus.mockResolvedValue({ configured: true, model: 'test-model' })
    await click('Back to chat')
    expect(container.querySelector('textarea')?.value).toBe('Keep this first message')
    expect(container.textContent).toContain('sample.txt')
    bridge.client.chat.mockResolvedValue({ conversation_id: 'first-chat', command_handled: false })
    await click('Send message')
    expect(bridge.client.chat).toHaveBeenCalledWith(null, 'Keep this first message',
      [expect.objectContaining({ name: 'sample.txt' })], expect.anything(), undefined, expect.anything())
    expect(container.querySelector('textarea')?.value).toBe('')
    expect(container.textContent).not.toContain('sample.txt')
  })

  it('shows repair steps immediately for an invalid installation', async () => {
    bridge.desktopAccess.mockResolvedValue(true)
    bridge.client.getStatus.mockRejectedValueOnce(new Error('Unavailable'))
    window.collie.coreState = vi.fn().mockResolvedValue({
      state: 'failed', error: 'I could not verify the bundled Node runtime. Please repair Collie.'
    })
    await launch()
    expect(bridge.client.getStatus).toHaveBeenCalledOnce()
    expect(container.querySelector('h1')?.textContent).toBe('Collie needs repair')
    expect(container.textContent).toContain('run the official installer')
    expect(container.textContent).not.toContain('Try again')
    expect(container.textContent).not.toContain('Node runtime')
  })

  it('opens existing configured profiles directly', async () => {
    bridge.client.getStatus.mockResolvedValue({ configured: true, model: 'existing-model' })
    bridge.secretCount.mockResolvedValue(1)
    bridge.desktopAccess.mockResolvedValue(true)
    await launch()
    expect(container.textContent).toContain('New conversation')
    expect(container.textContent).not.toContain('Connect a model to get AI replies.')
    expect(container.textContent).not.toContain('Sign in to Collie')
    expect(bridge.startSignIn).not.toHaveBeenCalled()
    expect(bridge.client.setMessenger).toHaveBeenCalledWith('', {})
  })
})
