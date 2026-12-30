// @vitest-environment jsdom
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import React from 'react'
import type { CollieEvent, CollieMessage } from '../src/renderer/src/lib/ipc'
import App from '../src/renderer/src/App'
import { setRuntimeAccess } from '../src/main/runtime-access'
import { coreSend, onCoreEvent, stopCoreBroker } from '../src/main/core-client'

// Substitute the native supervisor and account, retaining the actual broker,
// renderer client, composer and message list. Only the broker gets the token.
vi.mock('../src/main/python', () => ({
  coreState: () => ({ state: 'running', port: Number(process.env.COLLIE_TEST_PORT) }),
  expectedEngineSource: () => 'upstream',
  ipcToken: process.env.COLLIE_IPC_TOKEN,
  onCoreReady: vi.fn()
}))
vi.mock('../src/main/secrets', () => ({ loadSecrets: () => ({}) }))
vi.mock('../src/renderer/src/components/InteractiveColliePortrait', () => ({ default: () => null }))
vi.mock('../src/renderer/src/components/CollieFace', () => ({ default: () => null }))

it.runIf(process.env.COLLIE_TEST_PORT)('sends and displays a real offline core turn', async () => {
  const prompt = process.env.COLLIE_TEST_PROMPT!
  const reply = process.env.COLLIE_TEST_REPLY!
  setRuntimeAccess({ id: 'offline-fixture', expiresAt: Date.now() + 60000 })
  vi.stubGlobal('account', {
    desktopAccess: async () => true,
    onDesktopAccessChanged: () => () => {}
  })
  vi.stubGlobal('collie', {
    coreSend, onCoreEvent, storedSecretCount: async () => 1,
    petCommand: vi.fn(), updateActiveWork: vi.fn(), setDesktopMenu: async () => {}
  })
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener() {}, removeEventListener() {} }))
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} unobserve() {} })
  HTMLElement.prototype.scrollIntoView = vi.fn()
  HTMLElement.prototype.scrollTo = vi.fn()
  const container = document.body.appendChild(document.createElement('div'))
  const root = createRoot(container)
  let streamed = ''
  let final: CollieMessage | undefined
  const off = onCoreEvent(raw => {
    const event = raw as CollieEvent
    if (event.type === 'delta') streamed += event.text
    if (event.type === 'message' && event.message.role === 'assistant') final = event.message
  })
  try {
    root.render(<App />)
    const composer = await vi.waitUntil(() => container.querySelector('textarea'), { timeout: 10000 })
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(composer, prompt)
    composer.dispatchEvent(new Event('input', { bubbles: true }))
    const send = await vi.waitUntil(() => container.querySelector<HTMLButtonElement>(
      'button[aria-label="Send message"]:enabled'
    ), { timeout: 3000 })
    send.click()
    await vi.waitFor(() => {
      expect(streamed).toBe(reply)
      expect(final?.content).toBe(reply)
      // The streaming preview can already contain the entire reply before
      // React receives the final message. Only a saved row has its source ID.
      const row = document.getElementById(`source-${final?.id}`)
      expect(row, 'Missing settled assistant message').not.toBeNull()
      expect(row?.textContent).toContain(reply)
    }, { timeout: 10000 })
  } finally {
    root.unmount()
    off()
    stopCoreBroker()
    setRuntimeAccess(null)
    vi.unstubAllGlobals()
  }
}, 30000)
