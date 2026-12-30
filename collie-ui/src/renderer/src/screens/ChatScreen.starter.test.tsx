// @vitest-environment jsdom
import { setEngine } from '../lib/engine'
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DesktopAction } from '../../../shared/desktop-menu'
import type { AttachmentDraft, CollieEvent, Conversation } from '../lib/ipc'

interface InputProps {
  workspace: string
  busy: boolean
  text: string
  setText: (text: string) => void
  onSend: (text: string, attachments: AttachmentDraft[]) => Promise<boolean>
}

const hooks = vi.hoisted(() => {
  let input: InputProps | undefined
  let listener: ((event: CollieEvent) => void) | undefined
  const client = {
    on: vi.fn((next: (event: CollieEvent) => void) => {
      listener = next
      return () => {
        if (listener === next) listener = undefined
      }
    }),
    listConversations: vi.fn(),
    getStatus: vi.fn(),
    listCommands: vi.fn(),
    listPendingApprovals: vi.fn(),
    getMessages: vi.fn(),
    listThings: vi.fn().mockResolvedValue({ things: [] }),
    getActiveTask: vi.fn(),
    chat: vi.fn(),
    steerConversation: vi.fn(),
    setExecutionMode: vi.fn(),
    stopConversation: vi.fn(),
    deleteConversation: vi.fn(),
    activateProvider: vi.fn(),
    changePlan: vi.fn(),
    transcribe: vi.fn(),
    getStarterConversation: vi.fn()
  }
  return {
    client,
    captureInput: (props: InputProps) => { input = props },
    input: () => {
      if (!input) throw new Error('Chat input was not rendered')
      return input
    },
    listener: (): ((event: CollieEvent) => void) => {
      if (!listener) throw new Error('ChatScreen did not register its event listener.')
      return listener
    }
  }
})

vi.mock('../lib/ipc', () => ({ collieClient: hooks.client }))
vi.mock('../components/Sidebar', () => ({ default: () => <aside /> }))
vi.mock('../components/ChatInput', () => ({
  default: (props: InputProps) => { hooks.captureInput(props); return <form /> }
}))
vi.mock('../components/CollieFace', () => ({ default: () => <span /> }))
vi.mock('../components/InteractiveColliePortrait', () => ({ default: () => <aside /> }))
vi.mock('../components/approvals/ApprovalSheet', () => ({ default: () => null }))
vi.mock('../components/tasks/TaskProgress', () => ({
  default: () => null,
  isTaskTerminal: () => false
}))
vi.mock('../components/plans/planChange', () => ({
  PLAN_CHANGE_REQUEST_EVENT: 'collie:change-plan',
  publishPlanChangeResult: vi.fn()
}))
vi.mock('./SettingsScreen', () => ({ default: () => null }))
vi.mock('./AgentsScreen', () => ({ default: () => null }))
vi.mock('./SkillsScreen', () => ({ default: () => null }))
vi.mock('./RoutinesScreen', () => ({ default: () => null }))
vi.mock('./ConnectorsScreen', () => ({ default: () => null }))
vi.mock('../components/MessageList', () => ({
  default: ({ messages }: { messages: { content: string }[] }) => <ol>{messages.map(m => m.content)}</ol>
}))

import ChatScreen from './ChatScreen'

const starterConversation: Conversation = {
  id: 'starter-1',
  title: 'Getting started',
  created_at: '2026-08-05T00:00:00Z',
  updated_at: '2026-08-05T00:00:00Z',
  archived: 0
}

describe('ChatScreen starter-conversation opening', () => {
  let container: HTMLDivElement
  let root: Root
  let desktopAction: ((action: DesktopAction) => void) | undefined
  let desktopOff: ReturnType<typeof vi.fn>

  beforeEach(async () => {
    setEngine('legacy')
    ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
      .IS_REACT_ACT_ENVIRONMENT = true
    localStorage.clear()
    desktopAction = undefined
    desktopOff = vi.fn()
    hooks.client.on.mockClear()
    hooks.client.chat.mockReset().mockResolvedValue({ conversation_id: 'c-1' })
    hooks.client.listConversations.mockReset().mockResolvedValue({ conversations: [] })
    hooks.client.getStatus.mockReset().mockResolvedValue({})
    hooks.client.listCommands.mockReset().mockResolvedValue({ commands: [], agents: [], skills: [] })
    hooks.client.listPendingApprovals.mockReset().mockResolvedValue({ approvals: [] })
    hooks.client.getMessages.mockReset().mockResolvedValue({ messages: [] })
    hooks.client.getActiveTask.mockReset().mockResolvedValue({ task: null })
    hooks.client.getStarterConversation
      .mockReset()
      .mockResolvedValue({ conversation: starterConversation, greeted: true })
    Object.defineProperty(window, 'collie', {
      configurable: true,
      value: {
        onDesktopAction: vi.fn((listener: (action: DesktopAction) => void) => {
          desktopAction = listener
          return desktopOff
        }),
        setDesktopMenu: vi.fn().mockResolvedValue(undefined),
        updateActiveWork: vi.fn(),
        petCommand: vi.fn(),
        pickProjectFolder: vi.fn()
      }
    })
    container = document.createElement('div')
    root = createRoot(container)
  })

  afterEach(() => {
    act(() => root.unmount())
    setEngine('waiting')
  })

  it('opens the starter conversation (seeded greeting) right after connect', async () => {
    await act(async () => {
      root.render(
        <ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} autoOpenStarter />
      )
      await Promise.resolve()
    })
    // The empty active conversation is offered as the seed target.
    expect(hooks.client.getStarterConversation).toHaveBeenCalledWith(null)
    // The returned conversation becomes the open one.
    expect(hooks.client.getMessages).toHaveBeenCalledWith('starter-1')
  })

  it('does not open the starter when the shell did not just connect', async () => {
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
      await Promise.resolve()
    })
    expect(hooks.client.getStarterConversation).not.toHaveBeenCalled()
  })

  it('seeds the starter only once per mount (idempotent, no nagging)', async () => {
    await act(async () => {
      root.render(
        <ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} autoOpenStarter />
      )
      await Promise.resolve()
    })
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(hooks.client.getStarterConversation).toHaveBeenCalledTimes(1)
  })
  it('routes tray actions through the normal conversation controls', async () => {
    const navigate = vi.fn()
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={navigate} onRedoOnboarding={vi.fn()} />)
    })
    await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'recent-1' }))
    expect(navigate).toHaveBeenLastCalledWith('chat')
    expect(hooks.client.getMessages).toHaveBeenCalledWith('recent-1')
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({ conversations: [], activeId: 'recent-1' })
    await act(async () => desktopAction?.({ type: 'settings' }))
    expect(navigate).toHaveBeenLastCalledWith('settings')
    await act(async () => desktopAction?.({ type: 'new-chat' }))
    expect(navigate).toHaveBeenLastCalledWith('chat')
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({ conversations: [], activeId: null })
  })

  it('refreshes recent chats on a new message and rename, without updating for streamed tokens', async () => {
    const navigate = vi.fn()
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={navigate} onRedoOnboarding={vi.fn()} />)
    })
    const conversation = { ...starterConversation, id: 'fresh-chat', title: 'New chat' }
    hooks.client.chat.mockResolvedValueOnce({ conversation_id: conversation.id })
    await act(async () => hooks.input().onSend('Hello', []))
    hooks.client.listConversations.mockResolvedValue({ conversations: [conversation] })
    await act(async () => hooks.listener()({
      type: 'message', conversation_id: conversation.id,
      message: { id: 'user-1', conversation_id: conversation.id, role: 'user', content: 'Hello',
        created_at: conversation.created_at }
    }))
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({
      conversations: [{ id: 'fresh-chat', title: 'New chat' }], activeId: 'fresh-chat'
    })
    const updated = { ...conversation, title: 'Travel plans' }
    hooks.client.listConversations.mockResolvedValue({ conversations: [updated] })
    await act(async () => hooks.listener()({ type: 'conversation_updated', conversation: updated }))
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({
      conversations: [{ id: 'fresh-chat', title: 'Travel plans' }], activeId: 'fresh-chat'
    })
    vi.mocked(window.collie.setDesktopMenu).mockClear()
    hooks.client.listConversations.mockClear()
    await act(async () => {
      for (let i = 0; i < 20; i++) hooks.listener()({ type: 'delta', conversation_id: conversation.id, text: 'word ' })
    })
    expect(window.collie.setDesktopMenu).not.toHaveBeenCalled()
    expect(hooks.client.listConversations).not.toHaveBeenCalled()
  })

  it('explains a failed history load without disclosing the error or erasing earlier messages on retry', async () => {
    hooks.client.getMessages
      .mockResolvedValueOnce({ messages: [{ content: 'Previous history' }] })
      .mockRejectedValueOnce(new Error('Internal details'))
      .mockResolvedValueOnce({ messages: [{ content: 'Refreshed history' }] })
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    const select = (): void => desktopAction?.({ type: 'open-chat', conversationId: 'a' })
    await act(async () => select())
    expect(container.textContent).toContain('Previous history')
    await act(async () => select())
    expect(container.querySelector('[role="alert"]')?.textContent).toContain('Select it again')
    expect(container.textContent).not.toContain('Internal details')
    expect(container.textContent).toContain('Previous history')
    await act(async () => select())
    expect(container.textContent).toContain('Refreshed history')
    expect(container.textContent).not.toContain('Select it again')
  })

  it('limits the tray list to the ten most recent sidebar conversations', async () => {
    const conversations = Array.from({ length: 12 }, (_, index) => ({
      ...starterConversation, id: `chat-${index}`, title: `Chat ${index}`
    }))
    hooks.client.listConversations.mockResolvedValue({ conversations })
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({
      conversations: conversations.slice(0, 10).map(({ id, title }) => ({ id, title })), activeId: null
    })
  })

  it('switches project folders with tray selection and clears them for General Chat', async () => {
    const conversations = [
      { ...starterConversation, id: 'a', project_path: 'C:/project-a' },
      { ...starterConversation, id: 'b', project_path: 'C:/project-b' },
      { ...starterConversation, id: 'general', project_path: null }
    ]
    hooks.client.listConversations.mockResolvedValue({ conversations })
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'a' }))
    expect(hooks.input().workspace).toBe('C:/project-a')
    await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'b' }))
    expect(hooks.input().workspace).toBe('C:/project-b')
    hooks.client.chat.mockResolvedValue({ conversation_id: 'b' })
    await act(async () => { await hooks.input().onSend('Use B', []) })
    expect(hooks.client.chat).toHaveBeenLastCalledWith('b', 'Use B', [], 'execute',
      'C:/project-b', { mode: 'selected_folder' })
    await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'general' }))
    expect(hooks.input().workspace).toBe('')
    hooks.client.chat.mockResolvedValue({ conversation_id: 'general' })
    await act(async () => { await hooks.input().onSend('General', []) })
    expect(hooks.client.chat).toHaveBeenLastCalledWith('general', 'General', [], 'execute',
      undefined, { mode: 'selected_folder' })
  })

  it('adopts a new conversation when the first send is acknowledged before its echo', async () => {
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    await act(async () => { expect(await hooks.input().onSend('First message', [])).toBe(true) })
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({ conversations: [], activeId: 'c-1' })
  })

  it.each(['before', 'after'])('ignores the old chat echo %s acknowledgement on a new blank chat', async (order) => {
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'A' }))
    const acknowledge = deferSend('A', 'Old request')
    await act(async () => desktopAction?.({ type: 'new-chat' }))
    const echo = () => hooks.listener()({ type: 'message', conversation_id: 'A', message: {
      id: 'sent', conversation_id: 'A', role: 'user', content: 'Old request', created_at: starterConversation.created_at
    } })
    if (order === 'before') await act(async () => echo())
    await acknowledge()
    if (order === 'after') await act(async () => echo())
    expect(container.querySelector('h1')?.textContent).toBe('New conversation')
    expect(container.textContent).not.toContain('Old request')
  })

  function deferSend(id: string, text: string): () => Promise<void> {
    let acknowledge!: () => void
    hooks.client.chat.mockReturnValueOnce(new Promise(resolve => {
      acknowledge = () => resolve({ conversation_id: id })
    }))
    let accepted!: Promise<boolean>
    act(() => { accepted = hooks.input().onSend(text, []) })
    return async () => {
      await act(async () => { acknowledge(); expect(await accepted).toBe(true) })
    }
  }

  it.each(['older', 'newer'])('keeps only the latest first send when the %s receipt arrives first', async (first) => {
    const render = async (view: 'chat' | 'settings') => {
      await act(async () => {
        root.render(<ChatScreen activeView={view} onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
      })
    }
    await render('chat')
    const older = deferSend('A', 'Old request')
    await render('settings')
    await render('chat')
    const newer = deferSend('B', 'New request')
    for (const id of ['A', 'B']) {
      await act(async () => hooks.listener()({ type: 'message', conversation_id: id, message: {
        id, conversation_id: id, role: 'user', content: id === 'A' ? 'Old request' : 'New request',
        created_at: starterConversation.created_at
      } }))
    }
    await (first === 'older' ? older() : newer())
    await (first === 'older' ? newer() : older())
    expect(container.textContent).toContain('New request')
    expect(container.textContent).not.toContain('Old request')
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({ conversations: [], activeId: 'B' })
  })

  it('opens only the acknowledged chat’s early deliverable after the first user echo', async () => {
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    const acknowledge = deferSend('fresh', 'Make a report')
    await act(async () => {
      const emit = hooks.listener()
      emit({ type: 'message', conversation_id: 'fresh', message: {
        id: 'request', conversation_id: 'fresh', role: 'user', content: 'Make a report',
        created_at: starterConversation.created_at
      } })
      for (const id of ['background', 'fresh']) {
        emit({ type: 'artifact', conversation_id: id, artifact: {
          id, title: id + ' report', kind: 'document', path: '', size_bytes: 42,
          created_at: 1, status: 'ready', version: 1
        } })
      }
    })
    expect(container.querySelector('.things-panel')).toBeNull()
    await acknowledge()
    expect(container.querySelector('.things-panel')?.textContent).toContain('fresh report')
    expect(container.textContent).not.toContain('background report')
  })

  it('only adopts the acknowledged first chat with its own early echo', async () => {
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
    })
    const acknowledge = deferSend('fresh', 'First message')
    for (const id of ['background', 'fresh']) {
      await act(async () => hooks.listener()({ type: 'message', conversation_id: id, message: {
        id, conversation_id: id, role: 'user', content: id === 'fresh' ? 'First message' : 'Unrelated',
        created_at: starterConversation.created_at
      } }))
      expect(container.textContent).not.toContain('Unrelated')
    }
    await acknowledge()
    expect(window.collie.setDesktopMenu).toHaveBeenLastCalledWith({ conversations: [], activeId: 'fresh' })
    expect(container.textContent).toContain('First message')
  })

  it.each([
    { id: 'fresh', details: true },
    { id: 'fresh', details: false },
    { id: 'background', details: true }
  ])('routes a $id failure before the first receipt (details $details)', async ({ id, details }) => {
    const navigate = vi.fn()
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={navigate} onRedoOnboarding={vi.fn()} />)
    })
    const acknowledge = deferSend('fresh', 'First message')
    await act(async () => {
      const emit = hooks.listener()
      emit({ type: 'message', conversation_id: 'fresh', message: {
        id: 'request', conversation_id: 'fresh', role: 'user', content: 'First message',
        created_at: starterConversation.created_at
      } })
      emit({ type: 'thinking', conversation_id: id, state: 'error', phrase: '', pet_animation: 'concerned' })
      if (details) emit({ type: 'error', conversation_id: id, message: 'Check your provider',
        recovery_action: 'open_provider_settings' })
    })
    expect(container.textContent).not.toContain('Check your provider')
    await acknowledge()
    expect(container.textContent).toContain('First message')
    expect(hooks.input().busy).toBe(id !== 'fresh')
    const recovery = [...container.querySelectorAll('button')].find(b => b.textContent === 'Open provider settings')
    if (id === 'fresh' && details) {
      expect(container.querySelector('[role="alert"]')?.textContent).toBe('Check your provider')
      act(() => recovery!.click())
      expect(navigate).toHaveBeenCalledWith('settings')
    } else {
      expect(container.textContent).not.toContain('Check your provider')
      expect(recovery).toBeUndefined()
    }
  })

  it.each(['send', 'command', 'failed send', 'failed steer'])(
    'keeps the selected chat and stream after a late %s result', async (result) => {
      const conversations = ['A', 'B'].map(id => ({
        ...starterConversation, id, title: 'Chat ' + id, project_path: 'C:/' + id
      }))
      hooks.client.listConversations.mockResolvedValue({ conversations })
      hooks.client.getMessages.mockImplementation(async (id: string) => ({
        messages: [{ content: 'History ' + id }]
      }))
      await act(async () => {
        root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
      })
      await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'A' }))
      const steering = result === 'failed steer'
      if (steering) {
        act(() => hooks.listener()({ type: 'delta', conversation_id: 'A', text: 'In progress' }))
      }
      let finish!: () => void
      const pending = new Promise((resolve, reject) => {
        finish = () => result.startsWith('failed')
          ? reject(new Error('Chat A failure'))
          : resolve({ conversation_id: 'A', command_handled: result === 'command' })
      })
      const request = steering ? hooks.client.steerConversation : hooks.client.chat
      request.mockReturnValueOnce(pending)
      let accepted!: Promise<boolean>
      act(() => { accepted = hooks.input().onSend(result === 'command' ? '/status' : 'In A', []) })
      await act(async () => desktopAction?.({ type: 'open-chat', conversationId: 'B' }))
      act(() => hooks.input().setText('Draft for B'))
      act(() => hooks.listener()({ type: 'delta', conversation_id: 'B', text: 'New response' }))
      expect(hooks.input().busy).toBe(true)
      await act(async () => {
        finish()
        expect(await accepted).toBe(!result.startsWith('failed'))
      })
      expect(container.querySelector('h1')?.textContent).toBe('Chat B')
      expect(container.textContent).toContain('History B')
      expect(container.textContent).not.toContain('Chat A failure')
      expect(hooks.input().workspace).toBe('C:/B')
      expect(hooks.input().busy).toBe(true)
      expect(hooks.input().text).toBe('Draft for B')
    }
  )

})
