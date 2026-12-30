import { useEngine } from '../lib/engine'
import { supports, commandCapability, slashCapability } from '../../../shared/engine'
import NativeControlPanel from '../components/NativeControlPanel'
import { lazy, Suspense, startTransition, useCallback, useEffect, useRef, useState } from 'react'
import {
  collieClient,
  type AttachmentDraft,
  type BranchRequest,
  type ApprovalPreset,
  type ApprovalRequest,
  type CollieEvent,
  type CollieMessage,
  type CommandCatalog,
  type Conversation,
  type ExecutionMode,
  type FileAccessScope,
  type RuntimeStatus,
  type TaskState,
  type Thing,
  type ThinkingState
} from '../lib/ipc'
import Sidebar from '../components/Sidebar'
import TemporaryChat from '../components/TemporaryChat'
import MessageList from '../components/MessageList'
import SaveSkillPill, { SKILL_REQUEST } from '../components/SaveSkillPill'
import RememberPill from '../components/RememberPill'
import BrowserPanel from '../components/BrowserPanel'
import ComputerPanel from '../components/ComputerPanel'
import ChatInput from '../components/ChatInput'
import CollieFace from '../components/CollieFace'
import InteractiveColliePortrait from '../components/InteractiveColliePortrait'
import ThingPanel from '../components/things/ThingPanel'
import ThingsToggle from '../components/things/ThingsToggle'
// Keep model setup and recovery available as soon as chat renders.
import SettingsScreen from './SettingsScreen'
import type { AppView } from '../lib/navigation'
import { mergeStreamDelta, nextStreamReveal, visibleStreamText } from '../lib/stream'
import ApprovalSheet from '../components/approvals/ApprovalSheet'
import { isTaskTerminal } from '../components/tasks/TaskProgress'
import {
  applyTaskState,
  beginTaskHydration,
  isCurrentConversationEvent,
  isCurrentTaskHydration,
  recordTaskStateEvent
} from '../components/tasks/taskState'
import {
  PLAN_CHANGE_REQUEST_EVENT,
  publishPlanChangeResult,
  type PlanChangeRequest
} from '../components/plans/planChange'

function screenLoadFailure() {
  return { default: () => (
    <div className="p-6" role="alert">
      Collie could not open this view. Return to chat from the sidebar or restart Collie to try again.
    </div>
  ) }
}

const AgentsScreen = lazy(() => import('./AgentsScreen').catch(screenLoadFailure))
const SkillsScreen = lazy(() => import('./SkillsScreen').catch(screenLoadFailure))
const RoutinesScreen = lazy(() => import('./RoutinesScreen').catch(screenLoadFailure))
const ConnectorsScreen = lazy(() => import('./ConnectorsScreen').catch(screenLoadFailure))
const SharedWorkspace = lazy(() => import('./SharedWorkspace').catch(screenLoadFailure))

interface Props {
  activeView: AppView
  onNavigate: (view: AppView) => void
  onRedoOnboarding: () => void
  /** True right after first connect: open the starter conversation, no empty state. */
  autoOpenStarter?: boolean
}

interface TaskTiming {
  startedAt: number
  completedMs?: number
}

const PENDING_BRANCH = 'collie.pendingBranch'
function pendingBranch(): BranchRequest | null {
  try {
    const request = JSON.parse(localStorage.getItem(PENDING_BRANCH) || 'null')
    return request?.request_id && request.source_conversation_id && request.through_message_id ? request : null
  } catch {
    return null
  }
}

type FirstTurnEvent = Extract<CollieEvent, { type: 'message' | 'error' | 'thinking' | 'artifact' }>

function isTerminalThinking(state: ThinkingState['state']): boolean {
  return ['done', 'idle', 'error'].includes(state)
}

const FILE_ACCESS_STORAGE_KEY = 'collie.fileAccessScope'

export function loadFileAccessScope(): FileAccessScope {
  try {
    const parsed = JSON.parse(localStorage.getItem(FILE_ACCESS_STORAGE_KEY) || '{}') as {
      mode?: unknown
      roots?: unknown
    }
    if (parsed.mode === 'chosen_folders' && Array.isArray(parsed.roots)) {
      const roots = parsed.roots.filter(
        (root): root is string => typeof root === 'string' && Boolean(root.trim())
      )
      if (roots.length) return { mode: 'chosen_folders', roots }
    }
  } catch {
    // A damaged preference falls back to the narrow selected-folder scope.
  }
  return { mode: 'selected_folder' }
}

export function persistFileAccessScope(
  scope: FileAccessScope,
  storage: Pick<Storage, 'setItem'> = localStorage
): void {
  if (scope.mode === 'full_file_access') return
  storage.setItem(FILE_ACCESS_STORAGE_KEY, JSON.stringify(scope))
}

function formatElapsed(milliseconds: number): string {
  const totalSeconds = Math.max(1, Math.floor(milliseconds / 1000))
  if (totalSeconds < 60) return `${totalSeconds}s`
  const totalMinutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  if (totalMinutes < 60) return seconds ? `${totalMinutes}m ${seconds}s` : `${totalMinutes}m`
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60
  return minutes ? `${hours}h ${minutes}m` : `${hours}h`
}

/** Runs its own 1 s tick so the chat screen does not re-render per second. */
function ElapsedLabel({ timing }: { timing: TaskTiming | undefined }): React.JSX.Element | null {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!timing || timing.completedMs !== undefined) return
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [timing])
  if (!timing) return null
  return (
    <span className="elapsed-label">
      {timing.completedMs !== undefined
        ? `Worked on this for ${formatElapsed(timing.completedMs)}`
        : `Working on this for ${formatElapsed(now - timing.startedAt)}`}
    </span>
  )
}

function loadRecentProjects(): string[] {
  try {
    const parsed = JSON.parse(localStorage.getItem('collie.projects') || '[]')
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === 'string' && Boolean(item))
      : []
  } catch {
    return []
  }
}

export default function ChatScreen({
  activeView,
  onNavigate,
  onRedoOnboarding,
  autoOpenStarter = false
}: Props): React.JSX.Element {
  const engine = useEngine()
  const skills = supports(engine, 'skills')
  const agents = supports(engine, 'subagents')
  const temporary = supports(engine, 'temporary_chat')
  const [temporaryOpen, setTemporaryOpen] = useState(false)
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [messages, setMessages] = useState<CollieMessage[]>([])
  const [source, setSource] = useState<{ token: number; id: string } | null>(null)
  const [streamText, setStreamText] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [thinkingMap, setThinkingMap] = useState<Record<string, ThinkingState>>({})
  const [errorText, setErrorText] = useState('')
  const [providerRecovery, setProviderRecovery] = useState(false)
  const [planChangeNotice, setPlanChangeNotice] = useState('')
  const [portraitThinking, setPortraitThinking] = useState<ThinkingState | null>(null)
  const [isTyping, setIsTyping] = useState(false)
  const [draftText, setDraftText] = useState('')
  const [draftAttachments, setDraftAttachments] = useState<AttachmentDraft[]>([])
  const [skillOffer, setSkillOffer] = useState<string | null>(null)
  const offeredTasks = useRef(new Set<string>())
  const dismissSkillOffer = useCallback(() => setSkillOffer(null), [])
  // An untouched relative request makes sense only in the originating chat.
  useEffect(() => {
    setDraftText((text) => text === SKILL_REQUEST ? '' : text)
  }, [activeId])

  const [executionMode, setExecutionMode] = useState<ExecutionMode>(() =>
    localStorage.getItem('collie.executionMode') === 'plan' ? 'plan' : 'execute'
  )
  const [approvalPreset, setApprovalPreset] = useState<ApprovalPreset>('ask')
  const [fileAccessScope, setFileAccessScope] = useState<FileAccessScope>(loadFileAccessScope)
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([])
  const visibleApprovals = approvals.filter((item) => !item.conversation_id || item.conversation_id === activeId)
  const otherApprovals = approvals.filter((item) => item.conversation_id && item.conversation_id !== activeId)
  const [runtimeStatus, setRuntimeStatus] = useState<RuntimeStatus>({})
  const [commandCatalog, setCommandCatalog] = useState<CommandCatalog>({
    commands: [],
    agents: [],
    skills: []
  })
  const [projects, setProjects] = useState<string[]>(loadRecentProjects)
  const [currentProject, setCurrentProject] = useState('')
  const [taskTimings, setTaskTimings] = useState<Record<string, TaskTiming>>({})
  const [tasksByConversation, setTasksByConversation] = useState<Record<string, TaskState>>({})
  const [activeRoutineRuns, setActiveRoutineRuns] = useState<Set<string>>(new Set())
  const [activityReady, setActivityReady] = useState(false)
  const [cardPreview, setCardPreview] = useState<{ card_type: string; card_data: Record<string, unknown> } | null>(null)
  const [things, setThings] = useState<Thing[]>([])
  const [thingsOpen, setThingsOpen] = useState(false)
  const [thingsUnseen, setThingsUnseen] = useState<Set<string>>(new Set())
  const thingsRef = useRef<Thing[]>([])
  const thingsOpenRef = useRef(false)
  /** A manual close of the panel is respected for the rest of this chat. */
  const thingsManuallyClosedRef = useRef(false)
  const activeIdRef = useRef<string | null>(null)
  const firstEvents = useRef<FirstTurnEvent[] | null>(null)
  const streamRef = useRef('')
  const streamDisplayRef = useRef('')
  const streamTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const loadTokenRef = useRef(0)
  const [branchEnabled, setBranchEnabled] = useState(false)
  const [pending, setPending] = useState(pendingBranch)
  const [opening, setOpening] = useState<string | null>(null)
  const [branchStatus, setBranchStatus] = useState('')
  const [firstOrdinal, setFirstOrdinal] = useState<Record<string, number>>({})
  const [candidate, setCandidate] = useState<CollieMessage | null>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const submitting = useRef(false)
  const currentChat = conversations.find(c => c.id === activeId)
  const canSwitch = useRef(false)
  canSwitch.current = activeView === 'chat' && !temporaryOpen && !draftText && !draftAttachments.length
  useEffect(() => {
    if (candidate) dialog.current?.showModal()
  }, [candidate])
  const taskSnapshotGenerationRef = useRef<Record<string, number>>({})
  activeIdRef.current = activeId

  const stopStreamReveal = useCallback(() => {
    if (streamTimerRef.current) {
      clearTimeout(streamTimerRef.current)
      streamTimerRef.current = null
    }
  }, [])

  const scheduleStreamReveal = useCallback(() => {
    if (streamTimerRef.current) return

    const reveal = () => {
      const next = nextStreamReveal(streamDisplayRef.current, streamRef.current)
      streamDisplayRef.current = next
      startTransition(() => setStreamText(next))

      if (next !== visibleStreamText(streamRef.current)) {
        streamTimerRef.current = setTimeout(reveal, 32)
      } else {
        streamTimerRef.current = null
      }
    }

    streamTimerRef.current = setTimeout(reveal, 32)
  }, [])

  const refreshConversations = useCallback(async () => {
    try {
      const { conversations, branching_enabled } = await collieClient.listConversations()
      setBranchEnabled(Boolean(branching_enabled))
      setConversations(conversations)
      return conversations
    } catch {
      // core still starting; sidebar stays empty
    }
  }, [])

  const refreshRuntimeStatus = useCallback(async () => {
    try {
      setRuntimeStatus(await collieClient.getStatus())
    } catch {
      // The local core may still be starting.
    }
  }, [])

  const refreshApprovalPreset = useCallback(async () => {
    try {
      const { settings } = await collieClient.getSettings()
      const stored = settings['permissions.local_write_preset']
      if (stored === 'ask' || stored === 'allow') setApprovalPreset(stored)
    } catch {
      // Keep the conservative Ask me fallback until the core is available.
    }
  }, [])

  /** Keep the latest complete snapshot; a late response must not regress it. */
  const applyTaskSnapshot = useCallback((conversationId: string, task: TaskState | null) => {
    setTasksByConversation((previous) => applyTaskState(previous, conversationId, task))
  }, [])

  const hydrateActiveTask = useCallback(async (conversationId: string) => {
    const generation = beginTaskHydration(taskSnapshotGenerationRef.current, conversationId)
    try {
      const { task } = await collieClient.getActiveTask(conversationId)
      // A slow read must not erase a pushed state that arrived after the request.
      if (
        activeIdRef.current === conversationId &&
        isCurrentTaskHydration(taskSnapshotGenerationRef.current, conversationId, generation)
      ) {
        applyTaskSnapshot(conversationId, task)
      }
    } catch {
      // The core may still be reconnecting; the next ready event retries.
    }
  }, [applyTaskSnapshot])

  const refreshCommandCatalog = useCallback(async () => {
    try {
      setCommandCatalog(await collieClient.listCommands())
    } catch {
      // Commands remain usable when typed even if the palette is still loading.
    }
  }, [])

  const rememberProject = useCallback((path: string) => {
    setCurrentProject(path)
    if (!path) return
    setProjects((current) => {
      const next = [path, ...current.filter((item) => item !== path)].slice(0, 8)
      localStorage.setItem('collie.projects', JSON.stringify(next))
      return next
    })
  }, [])

  const openConversation = useCallback(async (id: string | null, projectPath?: string | null, sourceId?: string) => {
    const token = ++loadTokenRef.current
    firstEvents.current = null
    if (!id || id !== activeIdRef.current) setMessages([])
    setActiveId(id)
    setCandidate(null)
    setBranchStatus('')
    setSkillOffer(null)
    setStreamText('')
    setStreaming(false)
    setErrorText('')
    setProviderRecovery(false)
    setPlanChangeNotice('')
    setPortraitThinking(null)
    setCardPreview(null)
    setThings([])
    thingsRef.current = []
    setThingsOpen(false)
    thingsOpenRef.current = false
    thingsManuallyClosedRef.current = false
    setThingsUnseen(new Set())
    streamRef.current = ''
    streamDisplayRef.current = ''
    stopStreamReveal()
    if (projectPath !== undefined) rememberProject(projectPath || '')
    if (!id) return
    try {
      const { messages } = await collieClient.getMessages(id)
      // A slow load must never overwrite a conversation switched to meanwhile.
      if (token === loadTokenRef.current) {
        setMessages(messages)
        if (sourceId) setSource({ token, id: sourceId })
        void hydrateActiveTask(id)
        void collieClient
          .listThings(id)
          .then(({ things: loaded }) => {
            if (token !== loadTokenRef.current) return
            thingsRef.current = loaded
            setThings(loaded)
          })
          .catch(() => undefined)
      }
      return token === loadTokenRef.current
    } catch {
      if (token === loadTokenRef.current) {
        setErrorText('Collie could not load this chat. Select it again to retry.')
      }
      return false
    }
  }, [hydrateActiveTask, rememberProject, stopStreamReveal])

  const toggleThingsPanel = useCallback((): void => {
    const next = !thingsOpenRef.current
    thingsOpenRef.current = next
    setThingsOpen(next)
    if (next) {
      // Opening the panel counts as viewing everything currently inside it.
      setThingsUnseen(new Set())
    } else {
      thingsManuallyClosedRef.current = true
    }
  }, [])

  const closeThingsPanel = useCallback((): void => {
    thingsOpenRef.current = false
    setThingsOpen(false)
    thingsManuallyClosedRef.current = true
  }, [])

  const handleThingOpen = useCallback((thing: Thing): void => {
    const conversationId = activeIdRef.current
    if (!conversationId) return
    window.collie
      .thingOpen(conversationId, thing.id)
      .then((errorMessage) => {
        if (errorMessage) setErrorText(`I could not open "${thing.title}": ${errorMessage}`)
      })
      .catch((error: unknown) => {
        setErrorText(error instanceof Error ? error.message : `I could not open "${thing.title}".`)
      })
  }, [])

  const handleThingShowInFolder = useCallback((thing: Thing): void => {
    const conversationId = activeIdRef.current
    if (!conversationId) return
    window.collie
      .thingShowInFolder(conversationId, thing.id)
      .catch((error: unknown) => {
        setErrorText(error instanceof Error ? error.message : `I could not reveal "${thing.title}".`)
      })
  }, [])

  const handleThingSaveCopy = useCallback((thing: Thing): void => {
    const conversationId = activeIdRef.current
    if (!conversationId) return
    window.collie
      .thingSaveCopy(conversationId, thing.id)
      .then((result) => {
        // { saved: false } means the user cancelled the save dialog — the
        // dialog itself is the feedback, so only failures need surfacing.
        if (!result.saved) return
      })
      .catch((error: unknown) => {
        setErrorText(error instanceof Error ? error.message : `I could not save a copy of "${thing.title}".`)
      })
  }, [])

  useEffect(() => () => {
    stopStreamReveal()
  }, [stopStreamReveal])

  useEffect(() => {
    void Promise.all([
      refreshConversations(),
      refreshCommandCatalog(),
      refreshApprovalPreset(),
      collieClient
        .listPendingApprovals()
        .then((data) => setApprovals(data.approvals))
        .catch(() => undefined)
    ]).finally(() => setActivityReady(true))
  }, [refreshApprovalPreset, refreshCommandCatalog, refreshConversations])

  useEffect(() => {
    if (activeView === 'chat') {
      void refreshApprovalPreset()
      void refreshRuntimeStatus()
    }
  }, [activeView, refreshApprovalPreset, refreshRuntimeStatus])

  // Apply a conversation's saved mode once per switch — never re-stomp the
  // user's live selection on every conversation-list refresh.
  const appliedModeForRef = useRef<string | null>(null)
  useEffect(() => {
    if (activeId === appliedModeForRef.current) return
    const conversation = conversations.find((item) => item.id === activeId)
    if (activeId && !conversation) return
    appliedModeForRef.current = activeId
    setFileAccessScope(conversation?.branch ? { mode: 'selected_folder' } : loadFileAccessScope())
    if (conversation?.branch && activeId) {
      rememberProject('')
      void collieClient.setFileAccessScope(activeId, { mode: 'selected_folder' }).catch(() => undefined)
    }
    if (conversation?.execution_mode) setExecutionMode(conversation.execution_mode)
  }, [activeId, conversations, rememberProject])

  const handleChatEvent = useCallback(
    (event: CollieEvent) => {
      const current = activeIdRef.current
      switch (event.type) {
        case 'ready':
          setSkillOffer(null)
          // The core (re)started: re-sync everything — conversations, status,
          // the open conversation's messages, and any stuck thinking state.
          void refreshConversations()
          void refreshRuntimeStatus()
          void refreshCommandCatalog()
          void refreshApprovalPreset()
          setThinkingMap({})
          setStreaming(false)
          stopStreamReveal()
          streamRef.current = ''
          streamDisplayRef.current = ''
          setStreamText('')
          setCardPreview(null)
          setPortraitThinking(null)
          if (current) {
            collieClient
              .getMessages(current)
              .then(({ messages }) => {
                if (activeIdRef.current === current) setMessages(messages)
              })
              .catch(() => undefined)
            void hydrateActiveTask(current)
          }
          break
        case 'connection_opened':
          if (current) void hydrateActiveTask(current)
          break
        case 'approval_requested':
          setApprovals((current) =>
            current.some((item) => item.id === event.approval.id)
              ? current
              : [...current, event.approval]
          )
          if (!event.approval.conversation_id || event.approval.conversation_id === current) setPortraitThinking({
            state: 'waiting',
            phrase: 'Approval needed before I can continue.',
            pet_animation: 'concerned'
          })
          void window.collie?.petCommand(
            'status:concerned|Approval needed in Collie. Open the app to review.'
          )
          if (!document.hasFocus()) {
            try {
              if (
                Notification.permission === 'granted' ||
                Notification.permission === 'default'
              ) {
                const notification = new Notification('Collie needs your approval', {
                  body: 'Review the requested action so your task can continue.',
                  silent: false
                })
                notification.onclick = () => {
                  void window.collie?.showWindow()
                  onNavigate('chat')
                }
              }
            } catch {
              // The persistent pet bubble and in-app card remain available.
            }
          }
          break
        case 'approval_resolved':
          setApprovals((current) => current.filter((item) => item.id !== event.approval.id))
          void window.collie?.petCommand('status:dismiss')
          break
        case 'branch_context':
          setFirstOrdinal(prev => ({ ...prev, [event.conversation_id]: event.first_ordinal }))
          break
        case 'thinking': {
          const key = event.conversation_id || current
          if (!key) break
          const terminal = isTerminalThinking(event.state)
          if (key === current && event.state === 'error') setSkillOffer(null)
          if (key === current) setStreaming(!terminal)
          setTaskTimings((previous) => {
            const existing = previous[key]
            if (terminal) {
              if (!existing || existing.completedMs !== undefined) return previous
              return {
                ...previous,
                [key]: {
                  ...existing,
                  completedMs: Math.max(0, Date.now() - existing.startedAt)
                }
              }
            }
            if (existing && existing.completedMs === undefined) return previous
            return { ...previous, [key]: { startedAt: Date.now() } }
          })
          setThinkingMap((prev) => {
            const next = { ...prev }
            if (terminal) {
              delete next[key]
            } else {
              next[key] = event
            }
            return next
          })
          if (event.conversation_id === current || !event.conversation_id) {
            setPortraitThinking(event)
            if (event.phrase && !document.hasFocus()) {
              void window.collie?.petCommand(
                `status:${event.pet_animation}|${event.phrase.slice(0, 110)}`
              )
            } else {
              void window.collie?.petCommand(event.pet_animation)
            }
          }
          break
        }
        case 'delta':
          if (event.conversation_id === current) {
            streamRef.current = mergeStreamDelta(streamRef.current, event.text)
            setStreaming(true)
            scheduleStreamReveal()
          }
          break
        case 'card':
          if (event.conversation_id === current) {
            setCardPreview({ card_type: event.card_type, card_data: event.card_data })
          }
          break
        case 'artifact':
          if (event.conversation_id === current) {
            const thing = event.artifact
            const firstThing = thingsRef.current.length === 0
            const existing = thingsRef.current.find((t) => t.id === thing.id)
            thingsRef.current = [
              thing,
              ...thingsRef.current.filter((t) => t.id !== thing.id)
            ]
            setThings(thingsRef.current)
            // A brand-new thing is unseen until the panel (or its card) is
            // opened; a revision of an existing thing keeps its seen state.
            if (!existing && !thingsOpenRef.current) {
              setThingsUnseen((prev) => new Set(prev).add(thing.id))
            }
            // Calm default: the first thing of a chat opens the panel once;
            // a manual close is respected for the rest of that chat.
            if (firstThing && !thingsManuallyClosedRef.current) {
              thingsOpenRef.current = true
              setThingsOpen(true)
              setThingsUnseen(new Set())
            }
          }
          break
        case 'message': {
          const msg = event.message
          // Only a live, committed answer can offer a workflow. Progress events
          // may precede a failure, and history hydration must never replay it.
          if (current && msg.conversation_id === current) {
            const task = msg.task_state
            if (msg.role === 'assistant' && task?.status === 'completed') {
              const key = JSON.stringify([current, task.source, task.id])
              if (!offeredTasks.current.has(key)) {
                offeredTasks.current.add(key)
                setSkillOffer(msg.id)
              }
            } else {
              setSkillOffer(null)
            }
          }
          if (msg.conversation_id === current && msg.role !== 'assistant') {
            setMessages((prev) => {
              const existing = prev.findIndex((item) => item.id === msg.id)
              if (existing === -1) return [...prev, msg]
              const next = [...prev]
              next[existing] = msg
              return next
            })
          }
          if (msg.role === 'assistant' && isCurrentConversationEvent(msg.conversation_id, current)) {
            // The delivered message is authoritative: never queue a completed
            // answer behind the presentation timer.
            stopStreamReveal()
            streamRef.current = ''
            streamDisplayRef.current = ''
            setStreamText('')
            setStreaming(false)
            setCardPreview(null)
            setMessages((previous) => {
              const existing = previous.findIndex((item) => item.id === msg.id)
              if (existing === -1) return [...previous, msg]
              const next = [...previous]
              next[existing] = msg
              return next
            })
            void refreshRuntimeStatus()
            void refreshCommandCatalog()
            void refreshConversations()
            break
          }
          void refreshConversations()
          break
        }
        case 'conversation_updated':
          void refreshConversations()
          break
        case 'task_state':
          // Progress belongs to one conversation. Background routines and other chats stay hidden.
          if (event.conversation_id === current) {
            recordTaskStateEvent(taskSnapshotGenerationRef.current, event.conversation_id)
            applyTaskSnapshot(event.conversation_id, event.task)
          }
          break
        case 'error': {
          const key = event.conversation_id || current
          if (key) {
            setTaskTimings((previous) => {
              const existing = previous[key]
              if (!existing || existing.completedMs !== undefined) return previous
              return {
                ...previous,
                [key]: {
                  ...existing,
                  completedMs: Math.max(0, Date.now() - existing.startedAt)
                }
              }
            })
            setThinkingMap((prev) => {
              const next = { ...prev }
              delete next[key]
              return next
            })
          }
          if (event.message && (!event.conversation_id || event.conversation_id === current)) {
            stopStreamReveal()
            streamRef.current = ''
            streamDisplayRef.current = ''
            setStreaming(false)
            setErrorText(event.message)
            setProviderRecovery(event.recovery_action === 'open_provider_settings')
            setStreamText('')
            setCardPreview(null)
            setPortraitThinking({
              state: 'error',
              phrase: 'I hit a snag. I am still here.',
              pet_animation: 'concerned'
            })
            if (!document.hasFocus()) {
              void window.collie?.petCommand(
                'status:concerned|I hit a snag. Open Collie for details.'
              )
            }
          }
          break
        }
        case 'run_started':
          setActiveRoutineRuns((current) => new Set(current).add(event.run.id))
          break
        case 'run_completed':
        case 'run_failed':
          setActiveRoutineRuns((current) => {
            const next = new Set(current)
            next.delete(event.run.id)
            return next
          })
          break
        default:
          break
      }
    },
    [applyTaskSnapshot, hydrateActiveTask, onNavigate, refreshApprovalPreset, refreshCommandCatalog, refreshConversations, refreshRuntimeStatus, scheduleStreamReveal, stopStreamReveal]
  )

  useEffect(() => collieClient.on((event) => {
    // A first turn can finish (including a provider error with no answer)
    // before the send receipt identifies which chat owns the blank view.
    if (
      firstEvents.current &&
      (event.type === 'message' || event.type === 'error' || event.type === 'artifact' ||
        (event.type === 'thinking' && isTerminalThinking(event.state))) &&
      event.conversation_id
    ) {
      firstEvents.current.push(event)
    }
    handleChatEvent(event)
  }), [handleChatEvent])

  const activeThinking: ThinkingState | null = activeId
    ? (thinkingMap[activeId] ?? null)
    : null
  const activeAgents = (runtimeStatus.active_agents || []).filter(
    (agent) => agent.conversation_id === activeId
  )
  const recentAgents = (runtimeStatus.recent_agents || []).filter(
    (agent) => agent.conversation_id === activeId
  )
  const activeTiming = activeId ? taskTimings[activeId] : undefined
  // Reveal a source only after React has committed its owning transcript.
  useEffect(() => {
    if (source?.token === loadTokenRef.current) {
      window.dispatchEvent(new CustomEvent('collie-source-message', { detail: source.id }))
    }
  }, [source])

  useEffect(() => {
    let latestLink = 0
    const openChatLink = (event: MouseEvent): void => {
      const anchor = (event.target as Element | null)?.closest?.('a')
      const match = anchor?.getAttribute('href')?.match(/^#chat\/([a-zA-Z0-9_-]+)\/([a-zA-Z0-9_-]*)$/)
      if (!match) return
      event.preventDefault()
      event.stopImmediatePropagation()
      if (!canSwitch.current) {
        setErrorText('Send or clear your draft before opening another chat.')
        return
      }
      if (!activeId || activeView !== 'chat' || temporaryOpen) return
      const link = ++latestLink
      const token = loadTokenRef.current
      const current = (): boolean => link === latestLink && token === loadTokenRef.current && canSwitch.current
      void collieClient.readChatContext(activeId, match[1]).then(async () => {
        if (!current()) return
        const { conversations } = await collieClient.listConversations()
        if (!current()) return
        setConversations(conversations)
        const target = conversations.find((chat) => chat.id === match[1])
        await openConversation(match[1], target?.project_path ?? null, match[2])
      }).catch(() => {
        if (current()) setErrorText('That chat is not available for cross-chat access.')
      })
    }
    document.addEventListener('click', openChatLink, true)
    return () => {
      latestLink++
      document.removeEventListener('click', openChatLink, true)
    }
  }, [activeId, activeView, temporaryOpen, openConversation])

  const activeTask = activeId ? tasksByConversation[activeId] : undefined
  const taskIsActive = activeTask ? !isTaskTerminal(activeTask) : false
  const isWorkActive = streaming || activeThinking !== null || activeAgents.length > 0 || taskIsActive
  const branchBlock = draftText || draftAttachments.length
    ? 'Send or clear your draft and files first.'
    : isWorkActive || visibleApprovals.length
      ? 'Wait for work and approvals to finish.'
      : pending ? 'Finish the previous branch request first.' : ''

  async function openBranch(id: string, token: number): Promise<void> {
    setOpening(id)
    const rows = await refreshConversations()
    if (!rows?.some(c => c.id === id) || token !== loadTokenRef.current || !canSwitch.current) return
    const loaded = await openConversation(id, null)
    if (!loaded || loadTokenRef.current !== token + 1) return
    setOpening(null)
    setBranchStatus('Branch opened.')
    requestAnimationFrame(() => {
      if (loadTokenRef.current === token + 1) document.querySelector<HTMLTextAreaElement>('.conversation-panel textarea')?.focus()
    })
  }

  async function createBranch(request: BranchRequest): Promise<void> {
    if (submitting.current) return
    submitting.current = true
    const token = loadTokenRef.current
    dialog.current?.close()
    setCandidate(null)
    setBranchStatus('Creating branch…')
    try {
      localStorage.setItem(PENDING_BRANCH, JSON.stringify(request))
      setPending(request)
      const { conversation } = await collieClient.branchConversation(request)
      localStorage.removeItem(PENDING_BRANCH)
      setPending(null)
      setBranchStatus('')
      await openBranch(conversation.id, token)
    } catch (error) {
      setBranchStatus(error instanceof Error ? error.message : "I couldn't confirm the copy.")
      void refreshConversations()
    } finally {
      submitting.current = false
    }
  }

  // A committed answer may arrive before thinking and agent status settle.
  // Keep the offer pending until idle, but discard it if its context changes.
  const skillOfferRelevant = Boolean(
    skills && skillOffer && activeView === 'chat' && !temporaryOpen && activeId &&
    messages.at(-1)?.id === skillOffer && messages.at(-1)?.conversation_id === activeId &&
    !errorText && !visibleApprovals.length && runtimeStatus.configured !== false &&
    !draftText && !draftAttachments.length &&
    !/^\/create-skill(?:\s|$)/i.test(
      [...messages].reverse().find((message) => message.role === 'user')?.content.trim() ?? ''
    )
  )
  useEffect(() => {
    if (skillOffer && !skillOfferRelevant) setSkillOffer(null)
  }, [skillOffer, skillOfferRelevant])

  const activeAgentsCount = runtimeStatus.active_agents?.length ?? 0
  const thinkingCount = Object.keys(thinkingMap).length

  useEffect(() => {
    if (!activityReady) return
    void window.collie.updateActiveWork({
      chats: thinkingCount,
      approvals: approvals.length,
      routines: activeRoutineRuns.size,
      externalActions: activeAgentsCount
    })
    // Depend on primitives only: a fresh active_agents array from every
    // status poll must not re-fire this IPC call.
  }, [
    activeAgentsCount,
    activeRoutineRuns,
    activityReady,
    approvals.length,
    thinkingCount
  ])

  const elapsedLabel = activeTiming ? (
    <ElapsedLabel timing={activeTiming} />
  ) : undefined

  const send = useCallback(
    async (text: string, attachments: AttachmentDraft[]): Promise<boolean> => {
      const required = commandCapability('chat', { content: text })
      if (engine === 'waiting' || engine === 'incompatible' || (required && !supports(engine, required))) {
        setErrorText('This request is unavailable. Check the local engine in Settings under Updates.')
        return false
      }
      setSkillOffer(null)
      setErrorText('')
      setProviderRecovery(false)
      const conversationId = activeIdRef.current
      const token = loadTokenRef.current
      if (isWorkActive && conversationId) {
        try {
          await collieClient.steerConversation(conversationId, text)
        } catch (error) {
          if (token !== loadTokenRef.current) return false
          setErrorText(
            error instanceof Error
              ? error.message
              : 'I could not add those instructions to the active task.'
          )
          return false
        }
        return true
      }
      // These commands are handled by the core without starting a model turn.
      const isLocalCommand =
        attachments.length === 0 &&
        /^\/(?:start|get-started|help|new|status|agents|skills)(?:\s|$)/i.test(text.trim())
      if (runtimeStatus.configured === false && !isLocalCommand) {
        return false
      }
      const timing = { startedAt: Date.now() }
      if (conversationId) {
        setTaskTimings((previous) => ({
          ...previous,
          [conversationId]: timing
        }))
      }
      setPortraitThinking({
        state: 'startup',
        phrase: 'Thinking through your task…',
        pet_animation: 'working'
      })
      stopStreamReveal()
      streamRef.current = ''
      streamDisplayRef.current = ''
      setStreamText('')
      setStreaming(true)
      const pending: FirstTurnEvent[] | null = conversationId ? null : []
      firstEvents.current = pending
      // A remounted composer can start another blank chat without navigating.
      // Only the latest first send may adopt its chat ID or display an error.
      const ownsView = (): boolean => token === loadTokenRef.current && firstEvents.current === pending
      try {
        const { conversation_id, command_handled } = await collieClient.chat(
          conversationId,
          text,
          attachments,
          executionMode,
          currentProject || undefined,
          fileAccessScope
        )
        if (ownsView() && activeIdRef.current !== conversation_id) {
          if (command_handled) {
            await openConversation(conversation_id)
          } else {
            activeIdRef.current = conversation_id
            setActiveId(conversation_id)
            for (const event of pending ?? []) {
              if (event.conversation_id === conversation_id) handleChatEvent(event)
            }
          }
        }
        if (command_handled) void refreshCommandCatalog()
        void refreshConversations()
        return true
      } catch (e) {
        if (conversationId) {
          setTaskTimings((previous) => {
            if (previous[conversationId] !== timing) return previous
            const next = { ...previous }
            delete next[conversationId]
            return next
          })
        }
        if (!ownsView()) return false
        setStreaming(false)
        setErrorText(e instanceof Error ? e.message : String(e))
        setPortraitThinking({
          state: 'error',
          phrase: 'I could not start that response.',
          pet_animation: 'concerned'
        })
        return false
      } finally {
        if (firstEvents.current === pending) firstEvents.current = null
      }
    },
    [
      currentProject,
      executionMode,
      fileAccessScope,
      handleChatEvent,
      isWorkActive,
      runtimeStatus.configured,
      openConversation,
      engine,
      refreshCommandCatalog,
      refreshConversations,
      stopStreamReveal
    ]
  )

  const changeExecutionMode = useCallback((mode: ExecutionMode) => {
    setExecutionMode(mode)
    localStorage.setItem('collie.executionMode', mode)
    const conversationId = activeIdRef.current
    if (conversationId) {
      void collieClient.setExecutionMode(conversationId, mode).catch(() => undefined)
    }
  }, [])

  const changeApprovalPreset = useCallback((preset: ApprovalPreset) => {
    const previous = approvalPreset
    setApprovalPreset(preset)
    void collieClient.setApprovalPreset(preset).catch((error: unknown) => {
      setApprovalPreset(previous)
      setErrorText(error instanceof Error ? error.message : 'I could not change approval mode.')
    })
  }, [approvalPreset])

  const changeFileAccessScope = useCallback((scope: FileAccessScope) => {
    setFileAccessScope(scope)
    if (!currentChat?.branch) persistFileAccessScope(scope)
    // Apply the choice to the in-flight turn right away (the core keeps a
    // live per-conversation override that local file tools consult), not
    // only to the next message.
    const conversationId = activeIdRef.current
    if (conversationId) {
      collieClient.setFileAccessScope(conversationId, scope).catch(() => undefined)
    }
  }, [currentChat])

  const changeComposerProject = useCallback((path: string) => {
    if (!path) {
      // A conversation can persist its old project path in the core. Starting
      // a fresh General Chat makes the composer label and effective file scope
      // agree instead of silently retaining that previous project.
      void openConversation(null, '')
      return
    }
    rememberProject(path)
  }, [openConversation, rememberProject])

  const chooseFileAccessFolders = useCallback(async () => {
    try {
      const roots = await window.collie.pickFileAccessFolders()
      if (!roots.length) return
      changeFileAccessScope({ mode: 'chosen_folders', roots })
    } catch (error) {
      setErrorText(error instanceof Error ? error.message : 'I could not use those folders.')
    }
  }, [changeFileAccessScope])

  useEffect(() => {
    const requestChange = (event: Event): void => {
      const detail = (event as CustomEvent<PlanChangeRequest>).detail
      const conversationId = activeIdRef.current
      if (!detail || !conversationId) return

      const report = (state: 'requesting' | 'pending_safe_boundary' | 'paused' | 'error', message: string): void => {
        publishPlanChangeResult({ ...detail, state, message })
        if (activeIdRef.current === conversationId) setPlanChangeNotice(message)
      }

      const activePlanRun = activeTask?.source === 'plan_run' ? activeTask : null
      if (!activePlanRun) {
        // This is still a proposed plan: no run exists to pause.
        changeExecutionMode('plan')
        report('paused', 'Tell me what you would like to change, and I will revise the plan.')
        return
      }

      report('requesting', 'Asking Collie to pause at a safe boundary…')
      void collieClient
        .changePlan(conversationId, activePlanRun.id)
        .then((result) => {
          if (!result.requested || result.conversation_id !== conversationId || result.run_id !== activePlanRun.id) {
            throw new Error('Collie could not confirm a safe plan change.')
          }
          // The authenticated backend acknowledgement is the point at which Plan mode is safe.
          if (activeIdRef.current === conversationId) {
            setExecutionMode('plan')
            localStorage.setItem('collie.executionMode', 'plan')
          }
          if (result.status === 'pending_safe_boundary') {
            report(
              'pending_safe_boundary',
              'Collie is finishing its current safe step, then the plan will pause. Tell me what you would like changed.'
            )
          } else {
            report('paused', 'The current plan stopped at a safe boundary. Tell me what you would like to change.')
          }
        })
        .catch((error: unknown) => {
          report(
            'error',
            error instanceof Error ? error.message : 'Collie could not pause the plan safely. Please try again.'
          )
        })
    }
    window.addEventListener(PLAN_CHANGE_REQUEST_EVENT, requestChange)
    return () => window.removeEventListener(PLAN_CHANGE_REQUEST_EVENT, requestChange)
  }, [activeTask, changeExecutionMode])

  const newChat = useCallback(() => {
    onNavigate('chat')
    void openConversation(null)
  }, [onNavigate, openConversation])

  const selectConversation = useCallback((id: string) => {
    setTemporaryOpen(false)
    onNavigate('chat')
    const conversation = conversations.find((item) => item.id === id)
    if ((currentChat?.branch || conversation?.branch) && (draftText || draftAttachments.length)) {
      setErrorText('Send or clear your draft and files before switching chats.')
      return
    }
    void openConversation(id, conversation?.project_path ?? null)
  }, [conversations, currentChat, draftText, draftAttachments, onNavigate, openConversation])

  useEffect(() => {
    void window.collie?.setDesktopMenu?.({
      conversations: conversations.slice(0, 10).map(({ id, title }) => ({ id, title })),
      activeId
    }).catch(() => undefined)
  }, [conversations, activeId])

  useEffect(() => window.collie?.onDesktopAction?.((action) => {
    setTemporaryOpen(false)
    if (action.type === 'settings') onNavigate('settings')
    else if (action.type === 'new-chat') newChat()
    else if (action.type === 'open-chat') selectConversation(action.conversationId)
  }), [newChat, onNavigate, selectConversation])

  /** Open (or create, once) the getting-started conversation with its greeting. */
  const getStarted = useCallback(async () => {
    onNavigate('chat')
    try {
      const { conversation } = await collieClient.getStarterConversation(
        activeIdRef.current
      )
      await openConversation(conversation.id)
      void refreshConversations()
    } catch {
      // Core may still be starting — the sidebar lists the conversation once ready.
    }
  }, [onNavigate, openConversation, refreshConversations])

  // After first connect: straight into the starter conversation, never an
  // empty state. Runs once (the prop stays true across remounts of the shell).
  const starterOpenedRef = useRef(false)
  useEffect(() => {
    if (!autoOpenStarter || starterOpenedRef.current) return
    starterOpenedRef.current = true
    void getStarted()
  }, [autoOpenStarter, getStarted])

  const addProject = useCallback(async () => {
    try {
      const path = await window.collie.pickProjectFolder()
      if (!path) return
      rememberProject(path)
      onNavigate('chat')
      await openConversation(null)
    } catch (error) {
      setErrorText(error instanceof Error ? error.message : 'I could not open that folder.')
    }
  }, [onNavigate, openConversation, rememberProject])

  const openProject = useCallback((path: string) => {
    rememberProject(path)
    onNavigate('chat')
    void openConversation(null)
  }, [onNavigate, openConversation, rememberProject])

  const deleteConversation = useCallback(
    async (id: string) => {
      const title =
        conversations.find((item) => item.id === id)?.title || 'this conversation'
      if (!window.confirm(`Delete "${title}"? The conversation and its things are removed from Collie — the files stay on your computer. Independent branches keep their copied text.`)) return
      try {
        await collieClient.deleteConversation(id)
      } catch {
        setErrorText('I could not delete that conversation. Try again?')
        return
      }
      if (activeIdRef.current === id) {
        void openConversation(null)
      }
      void refreshConversations()
    },
    [conversations, openConversation, refreshConversations]
  )

  const stop = useCallback(async () => {
    setSkillOffer(null)
    const conversationId = activeIdRef.current
    if (!conversationId) return
    try {
      const result = await collieClient.stopConversation(conversationId)
      if (activeIdRef.current !== conversationId) return
      stopStreamReveal()
      streamRef.current = ''
      streamDisplayRef.current = ''
      setStreaming(false)
      setCardPreview(null)
      setRuntimeStatus((previous) => ({
        ...previous,
        active_agents: (previous.active_agents || []).filter(
          (agent) => agent.conversation_id !== conversationId
        )
      }))
      setThinkingMap((previous) => {
        const next = { ...previous }
        delete next[conversationId]
        return next
      })
      setTaskTimings((previous) => {
        const existing = previous[conversationId]
        if (!existing || existing.completedMs !== undefined) return previous
        return {
          ...previous,
          [conversationId]: {
            ...existing,
            completedMs: Math.max(0, Date.now() - existing.startedAt)
          }
        }
      })
      setPortraitThinking({
        state: 'idle',
        phrase: result.cancelled_subagents
          ? `Stopped everything, including ${result.cancelled_subagents} agent${result.cancelled_subagents === 1 ? '' : 's'}.`
          : 'Stopped. Ready when you are.',
        pet_animation: 'idle'
      })
    } catch {
      setErrorText('I could not stop that response cleanly.')
    }
  }, [stopStreamReveal])

  useEffect(() => {
    if (!isWorkActive) return
    const timer = setInterval(() => void refreshRuntimeStatus(), 1200)
    return () => clearInterval(timer)
  }, [isWorkActive, refreshRuntimeStatus])

  const changeProvider = useCallback(async (providerId: string) => {
    setErrorText('')
    setProviderRecovery(false)
    setPortraitThinking({
      state: 'searching',
      phrase: 'Switching models…',
      pet_animation: 'walk'
    })
    try {
      const result = await collieClient.activateProvider(providerId)
      if (!result.configured) throw new Error(result.error || 'That model could not connect.')
      await refreshRuntimeStatus()
      setPortraitThinking({ state: 'done', phrase: 'Model switched.', pet_animation: 'happy' })
    } catch (error) {
      setErrorText(error instanceof Error ? error.message : String(error))
      setPortraitThinking({
        state: 'error',
        phrase: 'The previous model is still selected.',
        pet_animation: 'concerned'
      })
    }
  }, [refreshRuntimeStatus])

  return (
    <div className="app-shell flex h-full">
      <Sidebar
        conversations={conversations}
        activeId={activeId}
        busyIds={new Set(Object.keys(thinkingMap))}
        activeView={activeView}
        onNavigate={(view) => { setTemporaryOpen(false); onNavigate(view) }}
        onSelect={selectConversation}
        onNewChat={() => { setTemporaryOpen(false); newChat() }}
        onTemporaryChat={temporary ? () => { onNavigate('chat'); setTemporaryOpen(true) } : undefined}
        onDelete={(id) => void deleteConversation(id)}
        workspace={currentProject}
        projects={projects}
        onProjectChange={openProject}
        onAddProject={() => void addProject()}
      />
      <Suspense fallback={<main className="p-6" role="status">Loading…</main>}>
      {temporaryOpen ? (
        temporary ? <TemporaryChat onClose={() => setTemporaryOpen(false)} /> : (
          <main className="p-6">
            <p role="status">Temporary chat is unavailable. Your draft was cleared.</p>
            <button className="secondary-button" onClick={() => setTemporaryOpen(false)}>Close</button>
          </main>
        )
      ) : activeView === 'settings' ? (
        <main className="settings-workspace min-w-0 flex-1 overflow-hidden">
          <SettingsScreen
            onRedoOnboarding={onRedoOnboarding}
            onNavigate={onNavigate}
            onGetStarted={() => void getStarted()}
          />
        </main>
      ) : activeView === 'agents' ? (
        agents ? <AgentsScreen key={String(skills)} /> : <UnavailableFeature name="Agents" />
      ) : activeView === 'skills' ? (
        skills ? <SkillsScreen /> : <UnavailableFeature name="Skills" />
      ) : activeView === 'loops' ? (
        supports(engine, 'routines') ? <RoutinesScreen /> : <UnavailableFeature name="Routines" />
      ) : activeView === 'connectors' ? (
        <ConnectorsScreen />
      ) : activeView === 'shared' ? (
        <SharedWorkspace onBack={() => onNavigate('chat')} personalMessages={messages.filter(message => !message.card_type)} />
      ) : (
      <main className="workspace flex min-w-0 flex-1 flex-col">
        <header className="workspace-header">
          <div>
            <h1>
              {activeId
                ? conversations.find((item) => item.id === activeId)?.title || 'Conversation'
                : 'New conversation'}
            </h1>
          </div>
          {things.length > 0 && (
            <ThingsToggle
              unseen={thingsUnseen.size}
              open={thingsOpen}
              onClick={toggleThingsPanel}
            />
          )}
        </header>
        {activeId && supports(engine, 'native_control') && <NativeControlPanel key={`native-${activeId}`} conversationId={activeId} />}
        <div className={`workspace-body flex min-h-0 flex-1 ${thingsOpen && things.length > 0 ? 'has-things' : ''}`}>
        <div className="conversation-panel">
          <MessageList key={activeId} messages={messages}
            branch={currentChat?.branch}
            branches={conversations.filter(c => c.branch?.parent_id === activeId)}
            branchBlock={branchBlock}
            firstOrdinal={firstOrdinal[activeId || '']}
            onBranch={branchEnabled ? setCandidate : undefined} streamText={streamText} streaming={streaming} cardPreview={cardPreview} activityLabel={streaming ? (activeThinking?.phrase || "Collie is thinking…") : undefined} />
        {candidate && (
          <dialog ref={dialog} aria-labelledby="branch-title" onCancel={() => setCandidate(null)}
            className="m-auto max-w-md rounded-2xl border p-6 shadow-xl backdrop:bg-black/30"
            style={{ background: 'var(--collie-surface, white)', color: 'var(--collie-text)', borderColor: 'var(--collie-border)' }}>
            <h2 id="branch-title" className="text-lg font-semibold">Start a new chat from this reply?</h2>
            <blockquote className="my-4 border-l-2 pl-3 text-sm break-words">{candidate.content.slice(0, 160)}{candidate.content.length > 160 && '…'}</blockquote>
            <p className="text-sm">This saves a separate copy of the conversation text up to this reply. Files and interactive cards stay here. Deleting this chat later won't delete the copy. Actions already taken still count.</p>
            <p className="mt-3 text-sm">Files, settings and personal memory can still reflect later changes. Making this chat private later won’t hide the copy.</p>
            <div className="mt-5 flex justify-end gap-3">
              <button type="button" className="rounded-lg px-3 py-2" onClick={() => { dialog.current?.close(); setCandidate(null) }}>Cancel</button>
              <button type="button" className="rounded-lg border px-3 py-2 font-medium" disabled={!!branchBlock || !branchEnabled}
                onClick={() => void createBranch({ source_conversation_id: candidate.conversation_id, through_message_id: candidate.id, request_id: crypto.randomUUID() })}>Create branch</button>
            </div>
          </dialog>
        )}
        {(branchStatus || opening || (branchEnabled && pending)) && (
          <div role="status" className="mx-4 mb-2 flex flex-wrap items-center gap-3 text-sm">
            {branchStatus}
            {opening && <button className="underline" disabled={!canSwitch.current} onClick={() => void openBranch(opening, loadTokenRef.current)}>Open branch</button>}
            {branchEnabled && pending && !submitting.current && <>
              <button className="underline" disabled={!canSwitch.current} onClick={() => void createBranch(pending)}>Retry branch</button>
              <button onClick={() => { localStorage.removeItem(PENDING_BRANCH); setPending(null); setBranchStatus('') }}>Dismiss</button>
            </>}
          </div>
        )}
        {errorText && (
          <div className="mx-4 mb-2 flex items-center gap-2 rounded-lg border px-3 py-2 text-sm"
            style={{ borderColor: 'var(--collie-snoot)' }}>
            <CollieFace size={16} />
            <span role="alert">{errorText}</span>
            {providerRecovery && <button type="button" className="shrink-0 rounded border px-3 py-1" onClick={() => { setErrorText(''); setProviderRecovery(false); onNavigate('settings') }}>Open provider settings</button>}
          </div>
        )}
        {planChangeNotice ? (
          <div
            className="mx-4 mb-2 rounded-lg border px-3 py-2 text-sm"
            style={{ borderColor: 'var(--collie-border)', color: 'var(--collie-text-muted)' }}
            role="status"
            aria-live="polite"
          >
            {planChangeNotice}
          </div>
        ) : null}
          {otherApprovals.length > 0 ? (
            <div className="mx-4 mb-2 text-sm" role="status">
              Approval needed in another chat.{' '}
              <button type="button" onClick={() => selectConversation(otherApprovals[0].conversation_id!)}>
                Open {conversations.find((item) => item.id === otherApprovals[0].conversation_id)?.title || 'chat'}
              </button>
            </div>
          ) : null}
          {visibleApprovals.length > 0 ? (
            <div className="approval-stack">
              {visibleApprovals.length > 1 ? (
                <div className="approval-stack-count" role="status">
                  {visibleApprovals.length} approvals waiting — approve them one at a time
                </div>
              ) : null}
              <ApprovalSheet
                key={visibleApprovals[visibleApprovals.length - 1].id}
                approval={visibleApprovals[visibleApprovals.length - 1]}
                inline
                onResolved={() =>
                  setApprovals((current) =>
                    current.filter(
                      (item) => item.id !== visibleApprovals[visibleApprovals.length - 1].id
                    )
                  )
                }
              />
            </div>
          ) : null}
          <BrowserPanel key={`browser-${activeId}`} conversationId={activeId} />
          <ComputerPanel key={`computer-${activeId}`} conversationId={activeId} />
          {engine === 'waiting' || engine === 'incompatible' ? (
            <p role="status" className="mx-4 mb-2 text-sm">
              {engine === 'waiting' ? 'Waiting for the local engine to reconnect…'
                : 'Collie could not verify this engine. Restart the app or check Settings under Updates.'}
            </p>
          ) : runtimeStatus.configured === false && (
            <div className="mx-4 mb-2 flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-sm"
              style={{ borderColor: 'var(--collie-border)' }}>
              <span>Connect a model to get AI replies.</span>
              <button type="button" className="rounded border px-3 py-1" onClick={() => onNavigate('settings')}>
                Open model settings
              </button>
            </div>
          )}
          <div className="portrait-composer-layout">
            <div className="composer-pills">
              <RememberPill conversationId={activeId} />
              {skillOfferRelevant && !isWorkActive && <SaveSkillPill key={skillOffer} onDismiss={dismissSkillOffer} />}
            </div>
            <InteractiveColliePortrait
              thinking={portraitThinking}
              phrase={portraitThinking?.phrase || 'Ready when you are.'}
              elapsedLabel={elapsedLabel}
              isTyping={isTyping}
              activeAgents={activeAgents}
              recentAgents={recentAgents}
            />
            <ChatInput
              text={draftText}
              setText={setDraftText}
              attachments={draftAttachments}
              setAttachments={setDraftAttachments}
              sendDisabled={engine === 'waiting' || engine === 'incompatible'}
              onSend={send}
              onStop={() => void stop()}
              busy={isWorkActive}
              steering={isWorkActive}
              mode={executionMode}
              onModeChange={changeExecutionMode}
              model={runtimeStatus.model}
              workspace={currentProject}
              projects={projects}
              providers={runtimeStatus.providers}
              onProviderChange={(providerId) => void changeProvider(providerId)}
              onProjectChange={changeComposerProject}
              onAddProject={() => void addProject()}
              onAddModel={() => onNavigate('settings')}
              approvalPreset={approvalPreset}
              onApprovalPresetChange={changeApprovalPreset}
              fileAccessScope={fileAccessScope}
              onFileAccessScopeChange={changeFileAccessScope}
              onChooseFileAccessFolders={() => void chooseFileAccessFolders()}
              onTypingChange={setIsTyping}
              conversationId={activeId}
              onPrepareVoice={() => collieClient.prepareVoice()}
              onTranscribe={async (audio) => (await collieClient.transcribe(audio)).text}
              commandCatalog={{
                agents: agents ? commandCatalog.agents : [],
                skills: skills ? commandCatalog.skills : [],
                commands: commandCatalog.commands.filter(({ name }) => {
                  const feature = slashCapability(name)
                  return !feature || supports(engine, feature)
                })
              }}
              taskProgress={activeTask && !isTaskTerminal(activeTask) ? activeTask : null}
              autofocus={autoOpenStarter}
            />
          </div>
        </div>
        {thingsOpen && things.length > 0 && (
          <ThingPanel
            things={things}
            unseenIds={thingsUnseen}
            conversationId={activeId ?? ''}
            onClose={closeThingsPanel}
            onOpen={handleThingOpen}
            onSaveCopy={handleThingSaveCopy}
            onShowInFolder={handleThingShowInFolder}
          />
        )}
        </div>
      </main>
      )}
      </Suspense>
      {activeView !== 'chat' && approvals.length > 0 ? (
        <div className="fixed bottom-4 right-4 z-50 flex w-80 flex-col gap-2">
          {approvals.map((approval, index) => (
            <ApprovalSheet
              key={approval.id}
              approval={approval}
              activeModal={index === approvals.length - 1}
              onResolved={() =>
                setApprovals((current) => current.filter((item) => item.id !== approval.id))
              }
            />
          ))}
        </div>
      ) : null}
    </div>
  )
}

function UnavailableFeature({ name }: { name: string }): React.JSX.Element {
  return (
    <main className="p-6">
      <h1>{name}</h1>
      <p role="status">These controls are unavailable until a compatible engine connects.
        Check Settings under Updates. Your saved settings are unchanged.</p>
    </main>
  )
}
