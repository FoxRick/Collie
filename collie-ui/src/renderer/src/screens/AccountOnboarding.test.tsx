// @vitest-environment jsdom
import { readFileSync } from 'node:fs'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AccountOnboarding from './AccountOnboarding'

vi.mock('../components/CollieFace', () => ({ default: () => null }))

let root: Root
let container: HTMLDivElement
const signedOut = { signedIn: false, email: null, expiresAt: null, access: 'unknown' as const }
const signedIn = { ...signedOut, signedIn: true, email: 'test@example.com' }
const desktopAccess = vi.fn()
const cancelSignIn = vi.fn()
let notify: (allowed: boolean) => void
const startSignIn = vi.fn()

beforeEach(() => {
  ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  localStorage.clear()
  desktopAccess.mockReset().mockResolvedValue(false)
  cancelSignIn.mockReset()
  startSignIn.mockReset().mockResolvedValue(signedIn)
  vi.stubGlobal('account', {
    desktopAccess,
    startSignIn,
    cancelSignIn,
    onDesktopAccessChanged: (callback: typeof notify) => {
      notify = callback
      return vi.fn()
    }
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

async function render(): Promise<void> {
  await act(async () => root.render(<AccountOnboarding><div>Choose your model</div></AccountOnboarding>))
}

async function click(label: string): Promise<void> {
  const button = [...container.querySelectorAll('button')].find((item) => item.textContent === label)
  expect(button).toBeDefined()
  await act(async () => button!.click())
}

describe('required account onboarding', () => {
  it('identifies the isolated preview without reading a session or offering production links', async () => {
    vi.stubGlobal('account', { isolatedPreview: true, desktopAccess, startSignIn })
    desktopAccess.mockResolvedValue(true)
    await render()
    expect(container.textContent).toContain('Collie Next Preview')
    expect(container.textContent).not.toContain('Choose your model')
    expect(container.querySelector('button, a')).toBeNull()
    expect(desktopAccess).not.toHaveBeenCalled()
    expect(startSignIn).not.toHaveBeenCalled()
  })

  it('still requires a verified desktop grant in the opt-in pilot', async () => {
    vi.stubGlobal('account', { ...window.account, authenticatedPilot: true })
    await render()
    expect(container.textContent).toContain('Collie Next Pilot')
    await click('Sign in or create an account')
    expect(startSignIn).toHaveBeenCalledOnce()
    expect(container.textContent).not.toContain('Choose your model')
    act(() => notify(true))
    expect(container.textContent).toContain('Choose your model')
    act(() => notify(false))
    expect(container.textContent).not.toContain('Choose your model')
  })

  it('keeps the sign-in label readable against the shared amber palette', async () => {
    await render()
    const button = container.querySelector('button')!
    expect(button.style.color).toBe('var(--collie-btn-primary-text)')
    const css = readFileSync('src/renderer/src/styles/globals.css', 'utf8')
    const luminance = (token: string): number => {
      const hex = css.match(new RegExp('--collie-' + token + ': #([0-9a-f]{6});', 'i'))![1]
      return [0.2126, 0.7152, 0.0722].reduce((sum, weight, index) => {
        const channel = parseInt(hex.slice(index * 2, index * 2 + 2), 16) / 255
        const linear = channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
        return sum + weight * linear
      }, 0)
    }
    for (const background of ['amber', 'btn-primary-hover']) {
      const ratio = (luminance(background) + 0.05) / (luminance('btn-primary-text') + 0.05)
      expect(ratio).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('retains a pending invitation across a failed sign-in and retry', async () => {
    const pendingInvite = vi.fn().mockResolvedValue('local-reference')
    Object.assign(window.account, { pendingInvite })
    startSignIn.mockRejectedValueOnce(new Error('Cancelled'))
    await render()
    await click('Sign in or create an account')
    expect(container.textContent).toContain('Invitation saved for review')
    await click('Sign in or create an account')
    expect(startSignIn.mock.calls).toEqual([[], []])
    await act(async () => notify(true))
    expect(container.textContent).toContain('Choose your model')
  })

  it('opens for an existing desktop session without browser sign-in', async () => {
    desktopAccess.mockResolvedValue(true)
    await render()
    expect(container.textContent).toContain('Choose your model')
    expect(startSignIn).not.toHaveBeenCalled()
  })

  it('allows callback retry without mounting the app until main grants access', async () => {
    startSignIn.mockRejectedValueOnce(new Error('The sign-in link expired.'))
    await render()
    await click('Sign in or create an account')
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('expired')
    expect(container.textContent).not.toContain('Choose your model')
    await click('Sign in or create an account')
    expect(container.textContent).not.toContain('Choose your model')
    await act(async () => notify(true))
    expect(container.textContent).toContain('Choose your model')
  })

  it('allows cancellation while waiting for the browser', async () => {
    let cancel!: (error: Error) => void
    startSignIn.mockReturnValue(new Promise((_resolve, reject) => { cancel = reject }))
    cancelSignIn.mockImplementation(async () => cancel(new Error('Sign-in was closed.')))
    await render()
    expect(container.textContent).toContain('heycollie.com')
    await click('Sign in or create an account')
    expect(container.querySelector('[role="status"]')?.textContent).toContain('inbox on this computer')
    expect(container.querySelector('button')?.disabled).toBe(true)
    await click('Cancel sign-in')
    expect(cancelSignIn).toHaveBeenCalledOnce()
    expect(container.querySelector('button')?.disabled).toBe(false)
    expect(container.textContent).not.toContain('Choose your model')
  })

  it('stays at sign-in if the account check fails', async () => {
    desktopAccess.mockRejectedValue(new Error('offline'))
    await render()
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('could not check')
    expect(container.textContent).not.toContain('Choose your model')
  })
})
