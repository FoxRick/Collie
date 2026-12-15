// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import TemporaryChat from './TemporaryChat'

const command = vi.hoisted(() => vi.fn())
vi.mock('../lib/ipc', () => ({ collieClient: { command, on: () => () => {} } }))

let root: Root
let field: HTMLTextAreaElement

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  command.mockReset().mockResolvedValue({ session_id: 'ghost:test' })

  const host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  await act(async () => root.render(<TemporaryChat onClose={() => {}} />))
  field = host.querySelector('textarea')!
})

afterEach(() => {
  act(() => root.unmount())
  document.body.replaceChildren()
  vi.unstubAllGlobals()
})

function typeDraft(text: string): void {
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(field, text)
    field.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

function enter(options: KeyboardEventInit = {}): boolean {
  const event = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true, ...options })
  act(() => { field.dispatchEvent(event) })
  return event.defaultPrevented
}

it('sends once on Enter and preserves the next draft while a reply is pending', () => {
  typeDraft('  ')
  enter()
  typeDraft('Hello')
  expect(enter()).toBe(true)
  expect(field.value).toBe('')
  expect(command).toHaveBeenCalledWith('temporary_turn', { session_id: 'ghost:test', content: 'Hello' })
  typeDraft('Next')
  enter()
  expect(field.value).toBe('Next')
  expect(command.mock.calls.filter(([name]) => name === 'temporary_turn')).toHaveLength(1)
})

it('leaves Shift+Enter and IME confirmation to the textarea', () => {
  typeDraft('你好')
  expect(enter({ shiftKey: true })).toBe(false)
  expect(enter({ isComposing: true })).toBe(false)
  expect(enter({ keyCode: 229 })).toBe(false)
  expect(field.value).toBe('你好')
  expect(command).toHaveBeenCalledTimes(1)
})
