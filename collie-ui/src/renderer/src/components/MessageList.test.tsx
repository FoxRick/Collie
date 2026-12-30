// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { beforeAll, describe, expect, it, vi } from 'vitest'
import { collieClient } from '../lib/ipc'
import MessageList from './MessageList'

beforeAll(() => {
  ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
    .IS_REACT_ACT_ENVIRONMENT = true
  Element.prototype.scrollIntoView = vi.fn()
})

describe('MessageList streaming output', () => {
  it('renders the live response as Markdown without a blinking cursor', () => {
    const container = document.createElement('div')
    const root = createRoot(container)

    act(() => root.render(
      <MessageList messages={[]} streamText="A **smooth** response" />
    ))

    expect(container.querySelector('strong')?.textContent).toBe('smooth')
    expect(container.textContent).toBe('A smooth response')
    expect(container.querySelector('.collie-thinking')).toBeNull()

    act(() => root.unmount())
  })

  it('does not auto-follow after the user scrolls away from the bottom', () => {
    const container = document.createElement('div')
    const root = createRoot(container)
    const scrollIntoView = vi.mocked(Element.prototype.scrollIntoView)
    scrollIntoView.mockClear()

    act(() => root.render(<MessageList messages={[]} streamText="First frame" />))
    const scroller = container.firstElementChild as HTMLDivElement
    Object.defineProperties(scroller, {
      scrollHeight: { configurable: true, value: 1_000 },
      clientHeight: { configurable: true, value: 300 },
      scrollTop: { configurable: true, value: 100, writable: true }
    })
    act(() => scroller.dispatchEvent(new Event('scroll', { bubbles: true })))
    const callsBeforeUpdate = scrollIntoView.mock.calls.length

    act(() => root.render(<MessageList messages={[]} streamText="Second frame" />))
    expect(scrollIntoView).toHaveBeenCalledTimes(callsBeforeUpdate)
    const jump = container.querySelector<HTMLButtonElement>('.chat-jump-latest')
    expect(jump?.textContent).toContain('Jump to latest')
    act(() => jump?.click())
    expect(scrollIntoView).toHaveBeenCalledTimes(callsBeforeUpdate + 1)
    act(() => root.render(<MessageList messages={[]} streamText="Third frame" />))
    expect(scrollIntoView).toHaveBeenCalledTimes(callsBeforeUpdate + 2)

    act(() => root.unmount())
  })

  it('keeps following paused after a small upward scroll and resumes at the bottom', () => {
    const container = document.createElement('div')
    const root = createRoot(container)
    const scrollIntoView = vi.mocked(Element.prototype.scrollIntoView)
    scrollIntoView.mockClear()
    act(() => root.render(<MessageList messages={[]} streamText="First frame" />))
    const scroller = container.firstElementChild as HTMLDivElement
    Object.defineProperties(scroller, {
      scrollHeight: { configurable: true, value: 1_000 },
      clientHeight: { configurable: true, value: 300 },
      scrollTop: { configurable: true, value: 700, writable: true }
    })
    act(() => scroller.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: -40 })))
    scroller.scrollTop = 660
    act(() => scroller.dispatchEvent(new Event('scroll', { bubbles: true })))
    const callsBeforeUpdate = scrollIntoView.mock.calls.length
    act(() => root.render(<MessageList messages={[]} streamText="Second frame" />))
    expect(scrollIntoView).toHaveBeenCalledTimes(callsBeforeUpdate)
    expect(container.querySelector('.chat-jump-latest')).not.toBeNull()
    scroller.scrollTop = 700
    act(() => scroller.dispatchEvent(new Event('scroll', { bubbles: true })))
    act(() => root.render(<MessageList messages={[]} streamText="Third frame" />))
    expect(scrollIntoView).toHaveBeenCalledTimes(callsBeforeUpdate + 1)
    expect(container.querySelector('.chat-jump-latest')).toBeNull()
    act(() => root.unmount())
  })

  it('shows a compact activity status without an empty answer before the first token', () => {
    const container = document.createElement('div')
    const root = createRoot(container)

    act(() => root.render(<MessageList messages={[]} streamText="" streaming />))
    expect(container.querySelector('[role="status"]')?.textContent).toContain('thinking')
    expect(container.querySelector('.message-bubble')).toBeNull()

    act(() => root.unmount())
  })

  it('replaces activity with the answer as soon as text arrives', () => {
    const container = document.createElement('div')
    const root = createRoot(container)

    act(() => root.render(<MessageList messages={[]} streamText="" streaming />))

    act(() => root.render(<MessageList messages={[]} streamText="Hello there" streaming />))
    expect(container.querySelector('.message-bubble')).not.toBeNull()
    expect(container.querySelector('[role="status"]')).toBeNull()
    expect(container.textContent).toContain('Hello there')

    act(() => root.unmount())
  })

  it('leaves no frame behind once the live stream ends', () => {
    const container = document.createElement('div')
    const root = createRoot(container)

    act(() => root.render(<MessageList messages={[]} streamText="Done" streaming />))
    expect(container.querySelector('.message-bubble')).not.toBeNull()

    act(() => root.render(<MessageList messages={[]} streamText="" />))
    expect(container.querySelector('.message-bubble')).toBeNull()

    act(() => root.unmount())
  })
})

describe('Independent conversation history', () => {
  it('reveals older anchors, binds the saved ID and keeps copied content inert', () => {
    const host = document.createElement('div')
    document.body.append(host)
    const root = createRoot(host)
    const onBranch = vi.fn()
    const reply = {
      role: 'assistant' as const, id: 'saved', conversation_id: 'child', created_at: '',
      content: '![image](https://example.invalid/image) [file](file:///private)',
      copied_ordinal: 1, branchable: true
    }
    const messages = [reply, ...Array.from({ length: 105 }, (_, i) => ({
      role: 'user' as const, id: String(i), conversation_id: 'child', created_at: '', content: 'later'
    }))]
    const render = (revealId: string, busy: boolean): void => {
      act(() => root.render(
        <MessageList messages={messages} onBranch={onBranch}
          streaming={busy} streamText={busy ? 'ongoing' : ''}
          branchBlock={busy ? 'Wait for work' : ''}
          branch={{ copied_count: 1, omitted_count: 1 }} />
      ))
      if (revealId) act(() => { window.dispatchEvent(new CustomEvent('collie-source-message', { detail: revealId })) })
    }
    render('', true)
    expect(host.querySelector('summary')).toBeNull()
    render('saved', true)
    expect(document.activeElement?.id).toBe('source-saved')
    expect(host.querySelectorAll('summary')).toHaveLength(1)
    expect(host.querySelector('details button:disabled')).toBeTruthy()
    expect(host.querySelector('#source-saved img, #source-saved a')).toBeNull()
    expect(host.textContent).toContain('Original unavailable')
    render('saved', false)
    act(() => host.querySelector<HTMLButtonElement>('details button')!.click())
    expect(onBranch).toHaveBeenCalledWith(reply)
    act(() => root.unmount())
    host.remove()
  })
})

it('bounds source jumps, pages both ways and returns focus to the latest transcript', () => {
  const container = document.createElement('div')
  document.body.append(container)
  const root = createRoot(container)
  const messages = Array.from({ length: 1000 }, (_, i) => ({
    id: String(i), role: 'user' as const, conversation_id: 'fixture',
    content: 'Message ' + i, created_at: '2026-08-01T00:00:00Z'
  }))
  const rows = (): number => container.querySelectorAll('[id^="source-"]').length
  const click = (text: string): void => {
    const control = Array.from(container.querySelectorAll('button')).find(b => b.textContent?.includes(text))
    expect(control).toBeDefined()
    act(() => control!.click())
  }
  try {
    act(() => root.render(<MessageList messages={messages} streamText="" />))
    expect(rows()).toBe(40)
    expect(container.querySelector('#source-999')).not.toBeNull()
    click('Dig up')
    expect(document.activeElement?.id).toBe('source-959')
    expect(rows()).toBe(40)
    act(() => { window.dispatchEvent(new CustomEvent('collie-source-message', { detail: '4' })) })
    expect(document.activeElement?.id).toBe('source-4')
    expect(rows()).toBe(40)
    act(() => root.render(<MessageList messages={messages} streamText="Live answer" streaming />))
    expect(container.textContent).not.toContain('Live answer')
    click('newer messages')
    expect(document.activeElement?.id).toBe('source-40')
    click('Jump to latest')
    expect(document.activeElement).toBe(container.querySelector('.chat-transcript'))
    expect(rows()).toBe(40)
    expect(container.querySelector('#source-999')).not.toBeNull()
    expect(container.textContent).toContain('Live answer')
  } finally {
    act(() => root.unmount())
    container.remove()
  }
})

it.each(['settled', 'streaming'])('keeps a pending %s shopping update and its result across pages', async (state) => {
  const container = document.createElement('div')
  document.body.append(container)
  const root = createRoot(container)
  const streaming = state === 'streaming'
  const card = {
    card_type: 'shopping_list',
    card_data: { categories: { Pantry: [{ id: 'oats', name: 'Oats' }] } }
  }
  const messages = Array.from({ length: 80 }, (_, i) => ({
    id: String(i), role: 'assistant' as const, conversation_id: 'fixture',
    content: '', created_at: '2026-08-01T00:00:00Z',
    ...(i === 79 && !streaming ? card : {})
  }))
  let finish!: () => void
  const command = vi.spyOn(collieClient, 'command').mockReturnValue(new Promise<void>(resolve => { finish = resolve }))
  const earlier = (): void => act(() => container.querySelector<HTMLButtonElement>('[role="log"] > button')!.click())
  const latest = (): void => act(() => container.querySelector<HTMLButtonElement>('.chat-jump-latest')!.click())
  try {
    act(() => root.render(
      <MessageList messages={messages} streamText="" streaming={streaming} cardPreview={streaming ? card : null} />
    ))
    const box = container.querySelector<HTMLButtonElement>('[role="checkbox"]')!
    act(() => box.click())
    earlier()
    expect(box.closest('[hidden]')).not.toBeNull()
    latest()
    act(() => container.querySelector<HTMLButtonElement>('[role="checkbox"]')!.click())
    expect(command).toHaveBeenCalledOnce()
    expect(box.disabled).toBe(true)
    expect(box.closest('[hidden]')).toBeNull()
    earlier()
    await act(async () => finish())
    latest()
    expect(container.querySelectorAll('[role="checkbox"]')).toHaveLength(1)
    expect(container.querySelector('[role="checkbox"]')).toBe(box)
    expect(box.getAttribute('aria-checked')).toBe('true')
    expect(command).toHaveBeenCalledOnce()
    act(() => root.render(<MessageList key="other" messages={[]} streamText="" />))
    expect(container.querySelector('[role="checkbox"]')).toBeNull()
  } finally {
    act(() => root.unmount())
    command.mockRestore()
    container.remove()
  }
})
