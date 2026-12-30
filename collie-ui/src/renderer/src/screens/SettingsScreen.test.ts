// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import type { UsageDashboard } from '../../../shared/usage'
import SettingsScreen, { clearAllDataNotice } from './SettingsScreen'

const hooks = vi.hoisted(() => {
  const client = {
    on: vi.fn(() => () => undefined),
    getStatus: vi.fn(async () => ({})),
    getSettings: vi.fn(async () => ({ settings: {} })),
    getUsageDashboard: vi.fn<() => Promise<UsageDashboard>>(),
    authStatus: vi.fn(async () => ({ signed_in: false }))
  }
  return { client }
})

vi.mock('lucide-react', () => ({
  ArrowLeft: () => null,
  Brain: () => null,
  ChartNoAxesColumn: () => null,
  ChevronDown: () => null,
  CircleUserRound: () => null,
  Cloud: () => null,
  Dog: () => null,
  KeyRound: () => null,
  Mic2: () => null,
  Palette: () => null,
  RefreshCw: () => null,
  RotateCcw: () => null,
  Send: () => null,
  ShieldCheck: () => null,
  UserRound: () => null
}))
vi.mock('../components/settings/ProviderManager', () => ({ default: () => null }))
vi.mock('../lib/ipc', () => ({ collieClient: hooks.client }))
vi.mock('../components/CollieFace', () => ({ default: () => null }))

beforeAll(() => {
  ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
    .IS_REACT_ACT_ENVIRONMENT = true
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('clear-all result reporting', () => {
  it('reports a complete clear only when every phase succeeded', () => {
    expect(clearAllDataNotice({
      cleared: true,
      partial: false,
      database_cleared: true,
      filesystem_cleared: true,
      warnings: []
    })).toContain('All clear')
  })

  it('reports filesystem warnings as a partial clear', () => {
    const notice = clearAllDataNotice({
      cleared: false,
      partial: true,
      database_cleared: true,
      filesystem_cleared: false,
      warnings: [
        {
          scope: 'filesystem',
          target: 'pairing.json',
          error: 'PermissionError: file is locked'
        }
      ]
    })

    expect(notice).toContain("cleared Collie's saved records")
    expect(notice).toContain("couldn't remove 1 local file or folder")
    expect(notice).not.toContain('All clear')
  })

  it('explains that files were preserved when the database clear failed', () => {
    const notice = clearAllDataNotice({
      cleared: false,
      partial: false,
      database_cleared: false,
      filesystem_cleared: false,
      warnings: [
        {
          scope: 'database',
          target: 'collie.db',
          error: 'RuntimeError: database is busy'
        }
      ]
    })

    expect(notice).toContain("couldn't clear Collie's database")
    expect(notice).toContain('left local files in place')
    expect(notice).not.toContain('All clear')
  })
})

describe('SettingsScreen back navigation', () => {
  it('renders a Back to chat button that navigates to chat', async () => {
    const container = document.createElement('div')
    const root = createRoot(container)
    const onNavigate = vi.fn()
    await act(async () => {
      root.render(createElement(SettingsScreen, { initialTab: 'onboarding', onNavigate }))
    })
    const button = container.querySelector<HTMLButtonElement>('.settings-back')
    expect(button).not.toBeNull()
    expect(button?.textContent).toContain('Back to chat')
    await act(async () => {
      button?.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    expect(onNavigate).toHaveBeenCalledWith('chat')
    act(() => root.unmount())
  })
})

describe('Usage in Models & API keys', () => {
  const load = hooks.client.getUsageDashboard
  const current = { start: '2026-11-01T00:00:00-04:00', messages: 2, tokens: 3456, incomplete: false, legacy: false }
  const older = { start: '2026-10-31T00:00:00-04:00', messages: 9, tokens: 0, incomplete: true, legacy: true }
  const report: UsageDashboard = {
    hourly: [
      { ...older, start: '2026-11-01T01:00:00-04:00', messages: 0 },
      { ...current, start: '2026-11-01T01:00:00-05:00', legacy: true }
    ],
    daily: [older, current],
    weekly: [{ ...current, start: '2026-10-26T00:00:00-04:00', messages: 11, incomplete: true, legacy: true }],
    monthly: [{ ...current, incomplete: true, tokens: 0 }],
    has_legacy: true
  }
  let container: HTMLDivElement
  let root: ReturnType<typeof createRoot>

  beforeEach(async () => {
    load.mockReset().mockResolvedValue(report)
    container = document.createElement('div')
    root = createRoot(container)
    await act(async () => root.render(createElement(SettingsScreen)))
  })
  afterEach(() => act(() => root.unmount()))

  async function click(label: string): Promise<void> {
    const button = [...container.querySelectorAll('button')].find((item) => item.textContent?.trim() === label)!
    await act(async () => button.click())
  }
  const counts = () => [...container.querySelectorAll('tbody td')].map((cell) => cell.textContent)

  it('loads only when expanded, switches views without reloading and discards hidden counts', async () => {
    expect(load).not.toHaveBeenCalled()
    await click('Usage on this device')
    expect(counts()).toEqual(['2', '3,456', '9', '—'])
    expect(container.textContent).toContain('UTC dates')
    expect(container.querySelector('thead')?.textContent).toContain('11')
    await click('Hourly')
    expect(counts()).toEqual(['2*', '3,456*', '—', '—'])
    expect(container.textContent).toContain('no hourly breakdown')
    expect(container.textContent).toContain('UTC-05:00')
    expect(container.textContent).toContain('UTC-04:00')
    await click('Weekly')
    expect(container.textContent).toContain('Monday')
    expect(counts()).toEqual(['11', '3,456*'])
    await click('Monthly')
    expect(counts()).toEqual(['2', '—'])
    await click('Usage on this device')
    expect(container.querySelector('table')).toBeNull()
    expect(load).toHaveBeenCalledTimes(1)
    await click('Usage on this device')
    expect(load).toHaveBeenCalledTimes(2)
    await click('Appearance')
    expect(container.textContent).not.toContain('Usage on this device')
  })

  it('keeps failures private and distinguishes an empty period from missing tokens', async () => {
    load.mockRejectedValueOnce(new Error('private error details'))
      .mockResolvedValueOnce({ ...report, daily: [{ ...current, messages: 0, tokens: 0 }] })
    await click('Usage on this device')
    expect(container.textContent).not.toContain('private error details')
    await click('Try again')
    expect(container.textContent).toContain('No usage recorded')
    await click('Refresh')
    expect(counts()).toContain('3,456')
  })
})
