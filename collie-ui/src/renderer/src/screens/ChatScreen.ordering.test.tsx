// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AttachmentDraft, CollieEvent, CollieMessage, TaskState } from '../lib/ipc'

interface ChatInputProps {
  workspace: string
  text: string
  setText: (value: string) => void
  attachments: AttachmentDraft[]
  setAttachments: (value: AttachmentDraft[]) => void
  onStop: () => void
  busy: boolean
  onSend: (text: string, attachments: AttachmentDraft[]) => Promise<boolean>
  fileAccessScope: { mode: string }
  onFileAccessScopeChange: (scope: { mode: string }) => void
  onProjectChange: (path: string) => void
  taskProgress?: TaskState | null
}

const hooks = vi.hoisted(() => {
  let listener: ((event: CollieEvent) => void) | undefined
  let chatInputProps: ChatInputProps | undefined
  const client = {
    on: vi.fn((next: (event: CollieEvent) => void) => {
      listener = next
      return () => {
        if (listener === next) listener = undefined
      }
    }),
    branchConversation: vi.fn(),
    setFileAccessScope: vi.fn().mockResolvedValue({}),
    listConversations: vi.fn(),
    readChatContext: vi.fn(),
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
    transcribe: vi.fn()
  }
  return {
    client,
    captureChatInput: (props: ChatInputProps): void => {
      chatInputProps = props
    },
    chatInput: (): ChatInputProps => {
      if (!chatInputProps) throw new Error('ChatScreen did not render ChatInput.')
      return chatInputProps
    },
    listener: (): ((event: CollieEvent) => void) => {
      if (!listener) throw new Error('ChatScreen did not register its event listener.')
      return listener
    }
  }
})

vi.mock('../lib/ipc', () => ({ collieClient: hooks.client }))
vi.mock('../components/Sidebar', () => ({
  default: ({ onTemporaryChat, onSelect }: { onTemporaryChat: () => void; onSelect: (id: string) => void }) => (
    <>
      <button data-temporary onClick={onTemporaryChat} />
      <button data-other onClick={() => onSelect('other')} />
      <button data-existing onClick={() => onSelect(conversationId)} />
    </>
  )
}))
vi.mock('../components/TemporaryChat', () => ({
  default: ({ onClose }: { onClose: () => void }) => <button data-close onClick={onClose} />
}))
vi.mock('./SharedWorkspace', () => ({ default: () => <aside data-shared /> }))
vi.mock('../components/ChatInput', () => ({
  default: (props: ChatInputProps) => {
    hooks.captureChatInput(props)
    return <form />
  }
}))
vi.mock('../components/CollieFace', () => ({ default: () => <span /> }))
vi.mock('../components/InteractiveColliePortrait', () => ({ default: () => <aside /> }))
vi.mock('../components/approvals/ApprovalSheet', () => ({ default: () => <div data-approval-sheet /> }))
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
  default: ({ messages, streaming, streamText, activityLabel }: { activityLabel?: string; messages: CollieMessage[]; streaming: boolean; streamText: string }) => (
    <ol data-activity={activityLabel} data-streaming={String(streaming)} data-stream-text={streamText}>
      {messages.map((message) => (
        <li data-message={`${message.role}:${message.id}`} key={message.id}>
          {message.content}
        </li>
      ))}
    </ol>
  )
}))

import { setEngine } from '../lib/engine'
import ChatScreen from './ChatScreen'

const conversationId = 'conversation-1'
const clickSource = (): void => {
  const link = document.createElement('a')
  link.href = '#chat/child/request'
  document.body.append(link)
  link.click()
  link.remove()
}

const message = (id: string, role: CollieMessage['role'], content: string): CollieMessage => ({
  id,
  conversation_id: conversationId,
  role,
  content,
  created_at: '2026-08-01T00:00:00Z'
})

describe('ChatScreen paced assistant completion order', () => {
  let container: HTMLDivElement
  let root: ReturnType<typeof createRoot>

  beforeEach(async () => {
    ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
      .IS_REACT_ACT_ENVIRONMENT = true
    vi.useFakeTimers()
    setEngine('legacy')
    localStorage.clear()
    hooks.client.on.mockClear()
    hooks.client.chat.mockReset().mockResolvedValue({ conversation_id: conversationId })
    hooks.client.listConversations.mockResolvedValue({ conversations: [] })
    hooks.client.readChatContext.mockReset().mockResolvedValue({ conversation_id: 'child' })
    hooks.client.getStatus.mockResolvedValue({})
    hooks.client.listCommands.mockResolvedValue({ commands: [], agents: [], skills: [] })
    hooks.client.listPendingApprovals.mockResolvedValue({ approvals: [] })
    hooks.client.getMessages.mockReset().mockResolvedValue({ messages: [] })
    hooks.client.getActiveTask.mockResolvedValue({ task: null })
    Object.defineProperty(window, 'collie', {
      configurable: true,
      value: {
        updateActiveWork: vi.fn(),
        petCommand: vi.fn(),
        pickProjectFolder: vi.fn()
      }
    })
    container = document.createElement('div')
    root = createRoot(container)
    await act(async () => {
      root.render(<ChatScreen activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
      await Promise.resolve()
    })
    // Live events belong to a selected chat. They cannot select one on a blank view.
    await act(async () => container.querySelector<HTMLButtonElement>('[data-existing]')!.click())
    hooks.client.getMessages.mockClear()
  })

  afterEach(() => {
    act(() => root.unmount())
    setEngine('waiting')
    vi.useRealTimers()
  })

  it('reconciles a lost branch response without overriding a newer navigation', async () => {
    const request = { source_conversation_id: 'original', through_message_id: 'older', request_id: crypto.randomUUID() }
    localStorage.setItem('collie.pendingBranch', JSON.stringify(request))
    const branch = { id: 'copy', title: 'Branch of Trips', branch: { copied_count: 2, omitted_count: 0 } }
    hooks.client.listConversations.mockResolvedValue({ conversations: [branch, { id: 'other' }], branching_enabled: true })
    let finish!: (result: unknown) => void
    hooks.client.branchConversation.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const click = (label: string): void => {
      const button = Array.from(container.querySelectorAll('button')).find(item => item.textContent === label)
      expect(button).toBeDefined()
      button!.click()
    }
    await act(async () => root.render(<ChatScreen key="restart" activeView="chat" onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />))
    await act(async () => click('Retry branch'))
    expect(hooks.client.branchConversation).toHaveBeenCalledWith(request)
    await act(async () => container.querySelector<HTMLButtonElement>('[data-other]')!.click())
    await act(async () => finish({ conversation: branch }))
    expect(localStorage.getItem('collie.pendingBranch')).toBeNull()
    expect(hooks.client.getMessages).toHaveBeenLastCalledWith('other')
    await act(async () => click('Open branch'))
    expect(hooks.client.getMessages).toHaveBeenLastCalledWith('copy')
    expect(hooks.client.setFileAccessScope).toHaveBeenCalledWith('copy', { mode: 'selected_folder' })
    await act(async () => hooks.chatInput().onFileAccessScopeChange({ mode: 'full_file_access' }))
    expect(hooks.chatInput().fileAccessScope.mode).toBe('full_file_access')
    await act(async () => container.querySelector<HTMLButtonElement>('[data-other]')!.click())
    expect(hooks.chatInput().fileAccessScope.mode).toBe('selected_folder')
  })

  it('shows parallel progress only in the owning chat and clears it on stop', async () => {
    await act(async () => hooks.chatInput().onSend('/parallel one | two', []))
    const phrase = 'Task 1: done · Task 2: retrying'
    const progress = { type: 'thinking' as const, state: 'processing', phrase, pet_animation: 'working' }
    await act(async () => hooks.listener()({ ...progress, conversation_id: conversationId }))
    expect(container.querySelector('ol')?.dataset.activity).toBe(phrase)
    await act(async () => hooks.listener()({ ...progress, conversation_id: 'other', phrase: 'Other tasks' }))
    expect(container.querySelector('ol')?.dataset.activity).toBe(phrase)
    await act(async () => hooks.listener()({ ...progress, conversation_id: conversationId, state: 'idle' }))
    expect(container.querySelector('ol')?.dataset.activity).toBeUndefined()
  })

  it('removes unsupported actions and never sends a temporary draft into saved chat', async () => {
    act(() => container.querySelector<HTMLButtonElement>('[data-temporary]')!.click())
    expect(container.querySelector('[data-close]')).toBeTruthy()
    act(() => setEngine({ source: 'upstream', version: '0.5.1', capabilities: [] }))
    expect(container.querySelector('[data-close]')).toBeNull()
    expect(container.querySelector('form')).toBeNull()
    expect(container.textContent).toContain('Temporary chat is unavailable')
    act(() => container.querySelector<HTMLButtonElement>('main button')!.click())
    await act(async () => {
      expect(await hooks.chatInput().onSend('/skill example', [])).toBe(false)
    })
    expect(hooks.client.chat).not.toHaveBeenCalled()
    act(() => setEngine({ source: 'upstream', version: '0.5.1', capabilities: ['skills'] }))
    await act(async () => hooks.chatInput().onSend('/skill example', []))
    expect(hooks.client.chat).toHaveBeenCalledOnce()
  })

  it('switches the transcript, live stream and project when opening an approval in another chat', async () => {
    hooks.client.listConversations.mockResolvedValue({ conversations: [
      { id: 'child', title: 'Destination', project_path: 'C:/destination' }
    ] })
    let resolveHistory!: (data: { messages: CollieMessage[] }) => void
    hooks.client.getMessages.mockReturnValueOnce(new Promise(resolve => { resolveHistory = resolve }))
    await act(async () => hooks.chatInput().onProjectChange('C:/source'))
    await act(async () => hooks.listener()({ type: 'message', conversation_id: conversationId,
      message: message('original', 'user', 'Source history') }))
    act(() => hooks.listener()({ type: 'delta', conversation_id: conversationId, text: 'Source stream' }))
    expect(container.textContent).toContain('Source history')
    expect(hooks.chatInput().busy).toBe(true)
    await act(async () => hooks.listener()({ type: 'approval_requested', approval: {
      id: 'child-approval', action: 'file_write', resource: 'draft', risk: 'local_write',
      display_json: '{}', conversation_id: 'child'
    } }))
    expect(container.querySelector('[data-approval-sheet]')).toBeNull()
    expect(container.textContent).toContain('Approval needed in another chat')
    const open = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Open Destination')!
    await act(async () => open.click())
    expect(container.querySelector('[data-approval-sheet]')).not.toBeNull()
    expect(container.textContent).not.toContain('Approval needed in another chat')
    expect(container.textContent).not.toContain('Source history')
    expect(hooks.chatInput().workspace).toBe('C:/destination')
    expect(hooks.chatInput().busy).toBe(false)
    await act(async () => resolveHistory({ messages: [
      { ...message('request', 'user', 'Destination history'), conversation_id: 'child' }
    ] }))
    expect(container.textContent).toContain('Destination history')
    await act(async () => vi.advanceTimersByTimeAsync(100))
    expect(container.querySelector('ol')?.dataset.streamText).toBe('')
  })

  it.each(['C:/destination', null])('uses the linked chat project (%s) for the next turn', async (project) => {
    await act(async () => hooks.chatInput().onProjectChange('C:/source'))
    await act(async () => hooks.listener()({ type: 'message', conversation_id: conversationId,
      message: message('original', 'user', 'Source history') }))
    // The new handoff has only just appeared in the conversation list.
    hooks.client.listConversations.mockResolvedValue({ conversations: [
      { id: 'child', title: 'Destination', project_path: project }
    ] })
    hooks.client.getMessages.mockResolvedValue({ messages: [
      { ...message('request', 'user', 'Destination history'), conversation_id: 'child' }
    ] })
    const revealed: string[] = []
    const onSource = (event: Event): void => {
      if (container.textContent?.includes('Destination history')) revealed.push((event as CustomEvent<string>).detail)
    }
    window.addEventListener('collie-source-message', onSource)
    try {
      await act(async () => clickSource())
    } finally {
      window.removeEventListener('collie-source-message', onSource)
    }
    expect(hooks.client.readChatContext).toHaveBeenCalledWith(conversationId, 'child')
    expect(revealed).toEqual(['request'])
    expect(hooks.chatInput().workspace).toBe(project ?? '')
    hooks.client.chat.mockResolvedValue({ conversation_id: 'child' })
    await act(async () => hooks.chatInput().onSend('Continue here', []))
    expect(hooks.client.chat).toHaveBeenCalledWith('child', 'Continue here', [], 'execute',
      project ?? undefined, { mode: 'selected_folder' })
  })

  it('keeps the original chat and folder when a source is private', async () => {
    await act(async () => hooks.chatInput().onProjectChange('C:/source'))
    await act(async () => hooks.listener()({ type: 'message', conversation_id: conversationId,
      message: message('original', 'user', 'Source history') }))
    hooks.client.readChatContext.mockRejectedValueOnce(new Error('Internal reason'))
    await act(async () => clickSource())
    expect(container.textContent).toContain('Source history')
    expect(container.textContent).toContain('not available for cross-chat access')
    expect(container.textContent).not.toContain('Internal reason')
    expect(hooks.chatInput().workspace).toBe('C:/source')
    expect(hooks.client.getMessages).not.toHaveBeenCalled()
  })

  it.each(['access', 'list', 'history'])('ignores late source %s after leaving the chat', async (phase) => {
    await act(async () => hooks.listener()({ type: 'message', conversation_id: conversationId,
      message: message('original', 'user', 'Source history') }))
    let resume!: () => void
    const pause = new Promise<void>((resolve) => { resume = resolve })
    const client = hooks.client
    if (phase === 'access') client.readChatContext.mockReturnValueOnce(pause.then(() => ({ conversation_id: 'child' })))
    if (phase === 'list') client.listConversations.mockReturnValueOnce(pause.then(() => ({
      conversations: [{ id: 'child', title: 'Destination', project_path: 'C:/destination' }]
    })))
    if (phase === 'history') client.getMessages.mockReturnValueOnce(pause.then(() => ({
      messages: [{ ...message('request', 'user', 'Destination history'), conversation_id: 'child' }]
    })))
    const onSource = vi.fn()
    window.addEventListener('collie-source-message', onSource)
    try {
      await act(async () => clickSource())
      await act(async () => hooks.chatInput().onProjectChange(''))
      await act(async () => resume())
      await act(async () => vi.advanceTimersByTimeAsync(5))
      expect(container.querySelector('h1')?.textContent).toBe('New conversation')
      expect(hooks.chatInput().workspace).toBe('')
      expect(onSource).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('collie-source-message', onSource)
    }
  })

  it('offers provider settings for credential failures without creating an assistant answer', async () => {
    const navigate = vi.fn()
    await act(async () => root.render(<ChatScreen activeView="chat" onNavigate={navigate} onRedoOnboarding={vi.fn()} />))
    await act(async () => hooks.chatInput().onSend('hello', []))
    await act(async () => hooks.listener()({ type: 'error', conversation_id: conversationId, message: 'Check your API key in Settings → Providers.', recovery_action: 'open_provider_settings' }))
    expect(container.textContent).toContain('API key')
    expect(container.querySelector('[data-message^="assistant:"]')).toBeNull()
    const button = [...container.querySelectorAll('button')].find((b) => b.textContent === 'Open provider settings')!
    expect(button).toBeDefined()
    act(() => button.click())
    expect(navigate).toHaveBeenCalledWith('settings')
  })

  it('shows the entire final answer immediately, even with a large reveal backlog', async () => {
    const emit = hooks.listener()
    await act(async () => emit({ type: 'message', conversation_id: conversationId,
      message: message('user-1', 'user', 'Explain this') }))
    const answer = message('answer', 'assistant', 'A complete answer. '.repeat(500))
    act(() => emit({ type: 'delta', conversation_id: conversationId, text: answer.content }))
    await act(async () => emit({ type: 'message', conversation_id: conversationId, message: answer }))
    expect(container.querySelector('[data-message="assistant:answer"]')?.textContent).toBe(answer.content)
    expect(container.querySelector('ol')?.dataset.streaming).toBe('false')
    await act(async () => vi.advanceTimersByTimeAsync(1_000))
    expect(container.querySelector('[data-message="assistant:answer"]')?.textContent).toBe(answer.content)
    expect(container.querySelector('ol')?.dataset.streamText).toBe('')
  })

  it('stops revealing buffered text when Stop is acknowledged', async () => {
    hooks.client.stopConversation.mockResolvedValue({ cancelled_subagents: 0 })
    const emit = hooks.listener()
    await act(async () => emit({ type: 'message', conversation_id: conversationId,
      message: message('user-stop', 'user', 'Start') }))
    act(() => emit({ type: 'delta', conversation_id: conversationId, text: 'Working '.repeat(500) }))
    expect(hooks.chatInput().busy).toBe(true)
    await act(async () => vi.advanceTimersByTimeAsync(32))
    const partial = container.querySelector('ol')?.dataset.streamText
    await act(async () => hooks.chatInput().onStop())
    await act(async () => vi.advanceTimersByTimeAsync(1_000))
    expect(container.querySelector('ol')?.dataset.streamText).toBe(partial)
    expect(container.querySelector('ol')?.dataset.streaming).toBe('false')
    expect(hooks.chatInput().busy).toBe(false)
  })

  it('clears a stale reveal timer when the core restarts', async () => {
    const emit = hooks.listener()
    await act(async () => emit({ type: 'message', conversation_id: conversationId,
      message: message('user-restart', 'user', 'Start') }))
    act(() => emit({ type: 'delta', conversation_id: conversationId, text: 'Old stream'.repeat(500) }))
    await act(async () => emit({ type: 'ready', protocol: 1, phrase: 'Ready' }))
    await act(async () => vi.advanceTimersByTimeAsync(1_000))
    expect(container.querySelector('ol')?.dataset.streamText).toBe('')
    expect(container.querySelector('ol')?.dataset.streaming).toBe('false')
  })

  it('keeps a completed assistant turn above a later user turn while its text catches up', async () => {
    const emit = hooks.listener()
    const firstUser = message('user-1', 'user', 'Make a plan')
    const assistant = message('assistant-1', 'assistant', 'Here is the full, paced response.')
    const laterUser = message('user-2', 'user', 'Actually, make it shorter')

    await act(async () => {
      emit({ type: 'message', conversation_id: conversationId, message: firstUser })
      await Promise.resolve()
    })
    act(() => emit({ type: 'delta', conversation_id: conversationId, text: assistant.content }))
    act(() => emit({ type: 'message', conversation_id: conversationId, message: assistant }))
    act(() => emit({ type: 'message', conversation_id: conversationId, message: laterUser }))

    expect([...container.querySelectorAll<HTMLElement>('[data-message]')].map((item) => item.dataset.message)).toEqual([
      'user:user-1',
      'assistant:assistant-1',
      'user:user-2'
    ])

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(container.querySelector('[data-message="assistant:assistant-1"]')?.textContent).toBe(
      assistant.content
    )
  })

  it('sends an explicit selected-folder scope for General Chat', async () => {
    act(() => hooks.chatInput().onProjectChange(''))
    await act(async () => {
      hooks.chatInput().onSend('Hello', [])
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(hooks.client.chat).toHaveBeenCalledWith(
      null,
      'Hello',
      [],
      'execute',
      undefined,
      { mode: 'selected_folder' }
    )
  })

  it('recovers from a rejected send and reports that the draft was not accepted', async () => {
    const message = "Collie's engine is restarting. Try again in a moment."
    hooks.client.chat.mockRejectedValueOnce(new Error(message))
    let accepted = true

    await act(async () => {
      accepted = await hooks.chatInput().onSend('Keep this draft', [])
    })

    expect(accepted).toBe(false)
    expect(container.querySelector('ol')?.dataset.streaming).toBe('false')
    expect(container.textContent).toContain(message)
  })

  describe('Save as skill', () => {
    const pill = (): HTMLButtonElement | null => container.querySelector('.save-skill-pill button')
    const emit = async (msg: CollieMessage): Promise<void> => {
      await act(async () => {
        hooks.listener()({ type: 'message', conversation_id: msg.conversation_id, message: msg })
      })
    }
    const completed = {
      ...message('answer', 'assistant', 'Private result'),
      task_state: {
        id: 'task', source: 'checklist', revision: 2, status: 'completed',
        title: 'Private title', completed_count: 2, total_count: 2, steps: []
      }
    } satisfies CollieMessage

    beforeEach(async () => {
      await emit(message('request', 'user', 'Private input'))
    })

    it('prepares one generic, editable command without sending or replaying it', async () => {
      const compose = vi.fn()
      window.addEventListener('collie:compose-command', compose, { once: true })
      await emit(completed)
      expect(pill()?.textContent).toBe('Save as skill')
      act(() => pill()!.click())
      const request = compose.mock.calls[0][0].detail
      expect(request).toMatch(/^\/create-skill /)
      expect(request).not.toContain('Private')
      expect(hooks.client.chat).not.toHaveBeenCalled()
      await emit({ ...completed, id: 'replay' })
      expect(pill()).toBeNull()
    })

    it('pauses dismissal on hover and expires after six seconds away', async () => {
      await emit(completed)
      act(() => pill()!.dispatchEvent(new MouseEvent('mouseover', { bubbles: true })))
      act(() => vi.advanceTimersByTime(7000))
      expect(pill()).toBeTruthy()
      act(() => pill()!.dispatchEvent(new MouseEvent('mouseout', { bubbles: true })))
      act(() => vi.advanceTimersByTime(6000))
      expect(pill()).toBeNull()
    })

    it('allows explicit dismissal for a completed plan', async () => {
      await emit({ ...completed, task_state: { ...completed.task_state, source: 'plan_run' } })
      act(() => container.querySelector<HTMLButtonElement>('[aria-label="Dismiss skill suggestion"]')!.click())
      expect(pill()).toBeNull()
    })

    it('ignores unrelated replies, background completions and unsuccessful tasks', async () => {
      await emit(message('plain', 'assistant', 'Hello'))
      expect(pill()).toBeNull()
      await emit({ ...completed, conversation_id: 'elsewhere' })
      expect(pill()).toBeNull()
      for (const status of ['active', 'cancelled', 'failed', 'blocked', 'stopped']) {
        await emit({ ...completed, task_state: { ...completed.task_state, status } })
        expect(pill()).toBeNull()
      }
    })

    it('leaves drafts and attachments alone and never resurfaces a skipped offer', async () => {
      const attachment = { name: 'draft', mime: 'text/plain', size: 1, data_url: 'data:,' }
      act(() => hooks.chatInput().setText('existing draft'))
      await emit(completed)
      expect(pill()).toBeNull()
      expect(hooks.chatInput().text).toBe('existing draft')
      act(() => {
        hooks.chatInput().setText('')
        hooks.chatInput().setAttachments([attachment])
      })
      await emit({ ...completed, task_state: { ...completed.task_state, id: 'next' } })
      expect(pill()).toBeNull()
      expect(hooks.chatInput().attachments).toEqual([attachment])
      act(() => hooks.chatInput().setAttachments([]))
      expect(pill()).toBeNull()
    })

    it('never carries a background completion out of temporary chat', async () => {
      act(() => container.querySelector<HTMLButtonElement>('[data-temporary]')!.click())
      await emit(completed)
      expect(pill()).toBeNull()
      act(() => container.querySelector<HTMLButtonElement>('[data-close]')!.click())
      expect(pill()).toBeNull()
    })

    it('never carries a background completion out of a shared workspace', async () => {
      const render = (activeView: 'chat' | 'shared'): void =>
        root.render(<ChatScreen activeView={activeView} onNavigate={vi.fn()} onRedoOnboarding={vi.fn()} />)
      await act(async () => render('shared'))
      expect(container.querySelector('[data-shared]')).toBeTruthy()
      await emit(completed)
      expect(pill()).toBeNull()
      await act(async () => render('chat'))
      expect(pill()).toBeNull()
    })

    it('starts the timer only after late thinking and agent updates settle', async () => {
      const thinking = (state: string): void => hooks.listener()({
        type: 'thinking', conversation_id: conversationId, state, phrase: '', pet_animation: 'working'
      })
      await act(async () => thinking('buddy'))
      hooks.client.getStatus.mockResolvedValue({
        active_agents: [{ id: 'helper', conversation_id: conversationId, phase: 'working', name: 'Helper' }]
      })
      await emit(completed)
      expect(pill()).toBeNull()
      await act(async () => thinking('done'))
      expect(pill()).toBeNull()
      await act(async () => vi.advanceTimersByTimeAsync(7200))
      hooks.client.getStatus.mockResolvedValue({})
      await act(async () => vi.advanceTimersByTimeAsync(1200))
      expect(pill()).toBeTruthy()
      act(() => vi.advanceTimersByTime(6000))
      expect(pill()).toBeNull()
    })

    it('waits for the committed answer and clears on core restart', async () => {
      await act(async () => hooks.listener()({
        type: 'task_state', conversation_id: conversationId, task: completed.task_state
      }))
      expect(pill()).toBeNull()
      await emit(completed)
      expect(pill()).toBeTruthy()
      await act(async () => hooks.listener()({ type: 'ready', protocol: 1, phrase: 'Ready' }))
      expect(pill()).toBeNull()
    })

    it('does not prompt recursively after a skill request', async () => {
      await emit(message('create', 'user', '/create-skill Make a workflow'))
      await emit(completed)
      expect(pill()).toBeNull()
    })
  })

  it('passes active task progress into the chat input window', async () => {
    const task: TaskState = {
      id: 'task-1',
      source: 'checklist',
      status: 'active',
      revision: 1,
      title: 'Prepare the update',
      completed_count: 0,
      total_count: 2,
      current_step_key: 'inspect',
      steps: [
        { key: 'inspect', title: 'Inspect the current UI', status: 'in_progress' },
        { key: 'update', title: 'Update the composer', status: 'pending' }
      ]
    }

    await act(async () => {
      hooks.listener()({
        type: 'message',
        conversation_id: conversationId,
        message: message('user-task', 'user', 'Prepare the update')
      })
      await Promise.resolve()
    })
    await act(async () => {
      hooks.listener()({ type: 'task_state', conversation_id: conversationId, task })
      await Promise.resolve()
    })

    expect(hooks.chatInput().taskProgress).toEqual(task)
  })

  it('starts a fresh General Chat instead of retaining an active project conversation scope', async () => {
    const emit = hooks.listener()
    await act(async () => {
      emit({ type: 'message', conversation_id: conversationId, message: message('user-1', 'user', 'Use a project') })
      await Promise.resolve()
    })

    await act(async () => {
      hooks.chatInput().onProjectChange('C:\\Project')
      await Promise.resolve()
    })
    await act(async () => {
      hooks.chatInput().onSend('Use the project', [])
      await Promise.resolve()
    })
    expect(hooks.client.chat).toHaveBeenLastCalledWith(
      conversationId,
      'Use the project',
      [],
      'execute',
      'C:\\Project',
      { mode: 'selected_folder' }
    )

    await act(async () => {
      hooks.chatInput().onProjectChange('')
      await Promise.resolve()
    })
    await act(async () => {
      hooks.chatInput().onSend('Start General Chat', [])
      await Promise.resolve()
    })
    expect(hooks.client.chat).toHaveBeenLastCalledWith(
      null,
      'Start General Chat',
      [],
      'execute',
      undefined,
      { mode: 'selected_folder' }
    )
  })
})
