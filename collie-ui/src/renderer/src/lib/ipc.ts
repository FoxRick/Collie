/**
 * CollieClient — typed client for the Python core's WebSocket IPC.
 * Auto-reconnects; commands fail closed while the core is unavailable.
 */
import type { UsageDashboard } from '../../../shared/usage'
import { setEngine } from './engine'
import type { EngineInfo } from '../../../shared/engine'
import type {
  ConnectorDefinitionInput,
  ConnectorDefinitionValidation,
  ConnectorImportPreview,
  ConnectorOperationResult,
  ConnectorToolInspection
} from '../../../shared/connectors'

export type {
  ConnectorAuthStrategy,
  ConnectorCredentialSubmission,
  ConnectorDefinitionInput,
  ConnectorDefinitionPreview,
  ConnectorDefinitionValidation,
  ConnectorFailure,
  ConnectorImportEntry,
  ConnectorImportFilePreview,
  ConnectorImportPreview,
  ConnectorOperationResult,
  ConnectorSecretInput,
  ConnectorToolInfo,
  ConnectorToolInspection,
  ConnectorTransport
} from '../../../shared/connectors'

export interface NativeWindow {
  hwnd: number
  pid: number
  started: string
  runtime: string
  title: string
}

export interface BranchRequest {
  source_conversation_id: string
  through_message_id: string
  request_id: string
}

export interface CollieMessage {
  copied_ordinal?: number
  branchable?: boolean
  id: string
  conversation_id: string
  role: 'user' | 'assistant'
  content: string
  card_type?: string | null
  card_data?: Record<string, unknown> | null
  attachments?: MessageAttachment[] | null
  /** Terminal task progress retained with the final assistant message. */
  task_state?: TaskState | null
  created_at: string
}

export interface MessageAttachment {
  name: string
  mime: string
  size: number
  preview_data_url?: string
}

/** One finished deliverable in the "Your things" panel (backend: ThingRecord). */
export interface Thing {
  id: string
  title: string
  kind: 'image' | 'document' | 'sheet' | 'pdf' | 'web' | 'file' | string
  path: string
  size_bytes: number
  /** Unix seconds (time.time()) as shipped by the backend — may arrive as number or string. */
  created_at: number | string
  status: string
  version: number
}

export interface AttachmentDraft extends MessageAttachment {
  data_url: string
}

export interface Conversation {
  branch?: {
    copied_count: number
    omitted_count: number
    parent_id?: string
    anchor_id?: string
    parent_title?: string
  }
  id: string
  title: string
  created_at: string
  updated_at: string
  archived: number
  execution_mode?: ExecutionMode
  project_path?: string | null
}

export interface LocalCollaborationEvent {
  event_id: string
  session_id: string
  kind: 'message' | 'edit' | 'delete'
  message_id: string
  author_id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  revision?: number
  created_at?: string
}

export type ExecutionMode = 'plan' | 'execute'
export type ApprovalPreset = 'ask' | 'allow'
export type FileAccessMode = 'selected_folder' | 'chosen_folders' | 'full_file_access'

export interface FileAccessScope {
  mode: FileAccessMode
  roots?: string[]
}

export interface ThinkingState {
  state: string
  phrase: string
  pet_animation: string
  conversation_id?: string
}

export type SubagentOutcome = 'ok' | 'error' | 'cancelled'

export interface ActiveAgent {
  id: string
  name: string
  phase: string
  task_description?: string
  conversation_id: string
  /** Wall-clock epoch ms (monotonic on the core converted for the UI). */
  started_at_ms?: number
  /** Present only on settled rows (recent activity). */
  ended_at_ms?: number
  outcome?: SubagentOutcome
}

export interface ProviderInfo {
  id: string
  name: string
  auth_type: string
  is_default: number
  model: string | null
  runtime_name?: string | null
  protocol?: 'openai' | 'anthropic' | null
  api_base?: string | null
  secret_name?: string | null
}

export interface ProviderCandidate {
  provider_id: string
  name: string
  auth_type: 'api-key'
  model?: string | null
  runtime_name?: string | null
  protocol?: 'openai' | 'anthropic'
  api_base?: string | null
  secret_name: string
  api_key?: string
}

export interface ProviderCandidateResult {
  provider?: ProviderInfo
  configured: boolean
  model?: string
  error?: string
  error_kind?: string
  validated?: boolean
  model_label?: string
  rolled_back?: boolean
  rollback_error?: string | null
  transaction_id?: string
}

export interface CatalogueProviderModel {
  id: string
  name: string
}

export interface CatalogueProvider {
  id: string
  name: string
  auth_type: string
  protocol: 'openai' | 'anthropic'
  api_base?: string | null
  default_model?: string | null
  key_prefixes: string[]
  tested: boolean
  help_url?: string | null
  models: CatalogueProviderModel[]
}

export interface RuntimeStatus {
  configured?: boolean
  model?: string
  workspace?: string
  providers?: ProviderInfo[]
  active_agents?: ActiveAgent[]
  /** Settled subagent rows (outcome + ended_at_ms), newest first. */
  recent_agents?: ActiveAgent[]
}

export interface ClearDataWarning {
  scope: 'database' | 'filesystem'
  target: string
  error: string
}

export interface ClearAllDataResult {
  cleared: boolean
  partial: boolean
  database_cleared: boolean
  filesystem_cleared: boolean
  warnings: ClearDataWarning[]
}

export interface ServiceField {
  key: string
  label: string
  secret: boolean
  placeholder: string
}

export interface ServiceInfo {
  id: string
  name: string
  category: string
  description: string
  auth: 'oauth' | 'api_key' | 'none'
  fields: ServiceField[]
  permissions: string[]
  available: boolean
  release_status: 'stable' | 'alpha' | 'coming_soon'
  note: string
  status: string
  account_info?: string | null
  connected_at?: string | null
  last_error?: string | null
}

export interface ConnectorCatalogItem {
  id: string
  name: string
  category: string
  description: string
  auth: 'oauth' | 'api_key' | 'none'
  driver: 'official_mcp' | 'official_api' | 'bundled_mcp' | 'custom_mcp'
  capabilities: string[]
  permissions: string[]
  featured: boolean
  available: boolean
  release_status: 'stable' | 'alpha' | 'coming_soon'
  note: string
  status: string
  connection_count: number
}

export interface ConnectorConnection {
  id: string
  provider_id: string
  provider_name: string
  display_name?: string | null
  account_label?: string | null
  driver: string
  auth_type: string
  status:
    | 'disconnected'
    | 'authorizing'
    | 'testing'
    | 'connected'
    | 'auth_required'
    | 'attention'
    | 'failed'
    | 'revoking'
  granted_scopes: string[]
  enabled_capabilities: string[]
  enabled_tools: string[]
  tool_policy: Record<string, string>
  connected_at?: string | null
  updated_at?: string | null
  last_verified_at?: string | null
  last_error_code?: string | null
  last_error_message?: string | null
  permissions: string[]
  capabilities: string[]
  route: string
  operation_id?: string | null
  operation_revision?: number
  failure?: import('../../../shared/connectors').ConnectorFailure | null
}

export type RemoteRevocationStatus =
  | 'pending'
  | 'revoked'
  | 'unsupported'
  | 'failed'
  | 'not_applicable'

export interface Subagent {
  id: string
  name: string
  description: string
  system_prompt: string
  filename: string
  created_at: string
  updated_at: string
  execution_posture: 'read_only' | 'inherit'
}

export interface SubagentStarter {
  name: string
  description: string
  system_prompt: string
  execution_posture?: 'read_only' | 'inherit'
}

export interface CollieSkill {
  enabled?: boolean
  overridden?: boolean
  content?: string
  revision?: string
  versions?: { version: number; source: string }[]
  name: string
  description: string
  source: 'workspace' | 'builtin' | string
  available: boolean
  unavailable_reason: string
  requirements?: {
    bins: string[]
    env: string[]
    missing_bins: string[]
    missing_env: string[]
  }
}

export interface SlashCommand {
  name: string
  description: string
  usage: string
  category: string
}

export interface CommandCatalog {
  commands: SlashCommand[]
  agents: Array<{
    name: string
    description: string
    execution_posture: 'read_only' | 'inherit'
  }>
  skills: CollieSkill[]
}

export interface CollieAutomation {
  id: string
  name: string
  description?: string
  schedule?: string
  timezone?: string
  schedule_json?: string | RoutineSchedule | null
  action_type?: string
  enabled: number
  routine_status?: 'enabled' | 'paused' | 'needs_attention'
  next_run_at?: string | null
  last_success_at?: string | null
  last_failure_at?: string | null
  plan_id?: string | null
  plan_version?: number | null
}

export interface RoutineSchedule {
  kind: 'once' | 'daily' | 'weekdays' | 'weekly' | 'monthly'
  time: string
  timezone: string
  days?: string[]
  day?: number
  date?: string
}

export interface ApprovalRequest {
  id: string
  action: string
  resource: string
  risk: string
  display_json: string
  run_id?: string | null
  conversation_id?: string | null
}

export interface ApprovalRule {
  id: string
  action: string
  resource_pattern: string
  effect: 'allow' | 'deny'
  scope_type: string
  scope_value?: string | null
}

export interface CollieRun {
  id: string
  status: string
  trigger_type: string
  scheduled_for?: string | null
  started_at?: string | null
  finished_at?: string | null
  error_message?: string | null
}

/** One snapshotted artifact edit (PR 2 versioned rollback rail). */
export interface ArtifactVersion {
  id: string
  artifact_type: string
  artifact_key: string
  version: number
  before_text?: string | null
  after_text?: string | null
  diff_text?: string | null
  evidence_json?: string | null
  source: string
  status: string
  created_at: string
}

export interface RollbackArtifactResult {
  rolled_back: boolean
  version_id: string
  artifact_type: string
  artifact_key: string
  version: number
}

/** One validated Gardener suggestion (proposed artifact change). */
export interface GardenerSuggestion {
  artifact_type: 'subagent' | 'agents' | 'vision' | 'memory_dream'
  artifact_key: string
  proposed_text: string
  rationale: string
  evidence_ids: string[]
}

/** One append-only memory write (ProfileStore mutation), newest first. */
export interface MemoryJournalEntry {
  id: number
  kind: 'fact' | 'person' | 'date' | string
  subject: string
  action: 'add' | 'update' | 'delete' | string
  value?: unknown
  created_at: string
}

/** A user-facing progress snapshot. It deliberately excludes tool traffic and model reasoning. */
export interface TaskStep {
  key: string
  title: string
  status: 'pending' | 'in_progress' | 'completed' | 'blocked' | 'skipped' | 'failed'
  summary?: string | null
  error_message?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export interface TaskState {
  id: string
  source: 'checklist' | 'plan_run'
  status: string
  revision: number
  title: string
  completed_count: number
  total_count: number
  current_step_key?: string | null
  created_at?: string | null
  updated_at?: string | null
  completed_at?: string | null
  steps: TaskStep[]
}

export interface ChangePlanResult {
  requested: boolean
  conversation_id: string
  run_id: string
  plan_id: string
  plan_version: number
  execution_mode: 'plan'
  status: 'pending_safe_boundary' | 'cancelled'
}

export interface MessengerInfo {
  id: string
  label: string
  emoji: string
  secrets: string[]
  enabled: boolean
  configured: boolean
  running: boolean
  connected: boolean
  deliver_automations: boolean
  error?: string | null
  approved: string[]
  pending: Array<{ code: string; sender_id: string }>
  qr?: string | null
  last_chat_id: string
}

export type CollieEvent =
  | { type: 'temporary_delta'; session_id: string; text: string }
  | { type: 'temporary_done'; session_id: string; content: string }
  | { type: 'ready'; protocol: number; phrase: string; engine?: EngineInfo; engineIncompatible?: boolean }
  /** Local client event emitted when a WebSocket (re)connects. */
  | { type: 'connection_opened' }
  | { type: 'connection_closed' }
  | ({ type: 'thinking' } & ThinkingState)
  | { type: 'delta'; conversation_id: string; text: string }
  | { type: 'branch_context'; conversation_id: string; first_ordinal: number }
  | { type: 'message'; conversation_id: string; message: CollieMessage }
  | { type: 'artifact'; conversation_id: string; artifact: Thing }
  | { type: 'card'; conversation_id: string; card_type: string; card_data: Record<string, unknown> }
  | { type: 'conversation_updated'; conversation: Conversation }
  | { type: 'error'; conversation_id?: string; id?: string; message: string; detail?: string; recovery_action?: 'open_provider_settings' }
  | { type: 'ok'; id?: string; data: Record<string, unknown> }
  | { type: 'messenger_qr'; messenger: string; qr: string }
  | { type: 'messenger_status'; messenger: string; status: string; error?: string }
  | { type: 'messenger_pairing'; messenger: string }
  | {
      type: 'automation'
      automation_id: string
      name: string
      conversation_id?: string
      content?: string
    }
  | { type: 'approval_requested'; approval: ApprovalRequest }
  | { type: 'approval_resolved'; approval: ApprovalRequest }
  | { type: 'plan_updated'; plan: Record<string, unknown> }
  | { type: 'task_state'; conversation_id: string; task: TaskState }
  | { type: 'routine_updated'; routine: CollieAutomation }
  | { type: 'run_started' | 'run_completed' | 'run_failed'; run: CollieRun }
  | {
      type: 'run_step_updated'
      conversation_id: string
      step: {
        run_id: string
        step_key: string
        status: string
        title: string
        output_summary?: string | null
        error_message?: string | null
      }
    }
  | {
      type:
        | 'connector_auth_started'
        | 'connector_status_changed'
        | 'connector_connected'
        | 'connector_failed'
        | 'connector_removed'
        | 'connector_tools_changed'
      provider_id?: string
      connection_id?: string
      definition_id?: string
      operation_id?: string
      operation_revision?: number
      status?: string
      message?: string
      failure?: import('../../../shared/connectors').ConnectorFailure
      origin?: string
      remote_revocation?: RemoteRevocationStatus
    }

type Listener = (event: CollieEvent) => void

const CORE_RESTARTING_MESSAGE = "Collie's engine is restarting. Try again in a moment."

type CollieConnectionErrorCode =
  | 'CORE_RESTARTING'
  | 'CONNECTION_INTERRUPTED'
  | 'CONNECTION_CLOSED'

export class CollieConnectionError extends Error {
  constructor(
    message = CORE_RESTARTING_MESSAGE,
    readonly code: CollieConnectionErrorCode = 'CORE_RESTARTING'
  ) {
    super(message)
    this.name = 'CollieConnectionError'
  }
}

interface PendingRequest {
  settle: (event: CollieEvent) => void
  fail: (error: Error) => void
}

export class CollieClient {
  // #122: the renderer no longer opens a WebSocket to the core. The main
  // process owns the single authenticated socket (core-client.ts broker) and
  // relays commands over Electron IPC (window.collie.coreSend) and pushes
  // core events back (window.collie.onCoreEvent). The per-boot token never
  // reaches this process.
  private listeners = new Set<Listener>()
  private pending = new Map<string, PendingRequest>()
  private seq = 0
  private closed = false
  private coreEventsUnsub: (() => void) | null = null
  private voicePreparation: Promise<{ ready: boolean }> | null = null
  connected = false

  /** Legacy transport arguments remain accepted; main now owns the connection. */
  constructor(
    _port = 3818,
    _token?: string | null,
    _random: () => number = Math.random
  ) {}

  /** Compatibility hook; endpoint selection belongs to the main-process broker. */
  applyEndpoint(_port: number): void {}

  /** Make the bridge the renderer's transport. Idempotent; no socket to open. */
  connect(): void {
    if (this.closed) return
    // Subscribe to the main-process broker's event stream. Real core
    // reachability is reported by the broker (it emits connection_opened /
    // ready only once its socket to the core is actually open), so this
    // method does NOT flip `connected` itself. That keeps the boot probe's
    // offline screen honest: a core that never starts never emits
    // connection_opened, so `connected` stays false and the user sees the
    // Offline screen rather than a dead-ende Welcome screen.
    const bridge = this.bridge()
    if (!this.coreEventsUnsub && bridge) {
      // Subscribe first. A live transition or logout supersedes a late snapshot.
      let acceptSnapshot = true
      const off = bridge.onCoreEvent((raw) => {
        const event = raw as CollieEvent
        if (event.type === 'connection_opened' || event.type === 'connection_closed') {
          acceptSnapshot = false
          setEngine('waiting')
        } else if (event.type === 'ready') {
          acceptSnapshot = false
          setEngine(event.engineIncompatible || event.protocol !== 1
            ? 'incompatible' : event.engine ?? 'legacy')
        }
        this.dispatch(event)
      })
      this.coreEventsUnsub = () => {
        acceptSnapshot = false
        off()
        setEngine('waiting')
      }
      void bridge.engineState?.().then((state) => {
        if (!acceptSnapshot) return
        this.connected = state !== 'waiting'
        setEngine(state)
      }).catch(() => { /* Remain unavailable until a live ready event. */ })
    }
  }

  close(): void {
    this.closed = true
    this.disconnect()
  }

  disconnect(): void {
    this.connected = false
    if (this.coreEventsUnsub) {
      this.coreEventsUnsub()
      this.coreEventsUnsub = null
    }
    this.failPending(
      new CollieConnectionError("Collie's engine connection closed.", 'CONNECTION_CLOSED')
    )
  }

  on(listener: Listener): () => void {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  /** Fan out a core event to listeners (and settle any matching reply). */
  private dispatch(event: CollieEvent): void {
    const id = 'id' in event ? (event.id as string | undefined) : undefined
    if (id && (event.type === 'ok' || event.type === 'error')) {
      // Replies are normally consumed by the command() promise (via the
      // bridge). If one still arrives here, settle the waiting request and
      // never fan it out to listeners — even if the caller timed out.
      this.pending.get(id)?.settle(event)
      return
    }
    // The broker only emits connection_opened / ready once its socket to the
    // core is genuinely open — that is the moment we are connected.
    if (event.type === 'connection_opened' || event.type === 'ready') {
      this.connected = true
    }
    if (event.type === 'connection_closed') this.connected = false
    for (const listener of this.listeners) listener(event)
  }

  private failPending(error: Error): void {
    const pending = [...this.pending.values()]
    this.pending.clear()
    for (const request of pending) request.fail(error)
  }

  /** Resolve the preload IPC bridge (absent in non-browser test environments). */
  private bridge(): Window['collie'] | undefined {
    return typeof window !== 'undefined' ? window.collie : undefined
  }

  /** Relay one command frame to the core via main's guarded IPC bridge. */
  private send(frame: Record<string, unknown>): Promise<unknown> {
    const bridge = this.bridge()
    if (!bridge?.coreSend) {
      return Promise.reject(new CollieConnectionError())
    }
    return bridge.coreSend(frame)
  }

  /** Fire a command and await its ok/error reply. */
  nativeControl(
    conversationId: string,
    operation: 'discover' | 'select' | 'observe' | 'focus' | 'click' | 'type' | 'scroll' | 'stop',
    options: { target?: NativeWindow; scope?: 'unsaved_editor'; text?: string; direction?: 'up' | 'down' } = {}
  ): Promise<{ windows?: NativeWindow[]; selected?: boolean; stopped?: boolean; ok?: boolean }> {
    return this.command('native_control', { conversation_id: conversationId, operation, ...options }, 330_000)
  }

  command<T = Record<string, unknown>>(
    type: string,
    payload: Record<string, unknown> = {},
    timeoutMs = 120_000
  ): Promise<T> {
    // The renderer no longer holds a WebSocket; main's broker connects to the
    // core on demand. Fail closed only when the client (or the bridge) is
    // gone — relaying is otherwise always attempted, so a healthy core is
    // reached even before a `connection_opened` arrives.
    if (this.closed) {
      return Promise.reject(
        new CollieConnectionError("Collie's engine connection closed.", 'CONNECTION_CLOSED')
      )
    }

    const id = `c${++this.seq}`
    const frame = { type, id, ...payload }
    return new Promise<T>((resolve, reject) => {
      let timer: ReturnType<typeof setTimeout> | null = null
      let settled = false
      const finish = (action: () => void): void => {
        if (settled) return
        settled = true
        if (timer) clearTimeout(timer)
        this.pending.delete(id)
        action()
      }
      const pending: PendingRequest = {
        settle: (event) => {
          finish(() => {
            if (event.type === 'ok') resolve(event.data as T)
            else reject(new Error((event as { message?: string }).message || 'error'))
          })
        },
        fail: (error) => finish(() => reject(error))
      }
      timer = setTimeout(() => {
        pending.fail(new Error('Collie took too long to answer.'))
      }, timeoutMs)
      this.pending.set(id, pending)
      this.send(frame).then(
        (data) => finish(() => resolve(data as T)),
        (error) =>
          finish(() =>
            reject(error instanceof Error ? error : new Error(String(error)))
          )
      )
    })
  }

  chat(
    conversationId: string | null,
    content: string,
    attachments: AttachmentDraft[] = [],
    executionMode: ExecutionMode = 'execute',
    projectPath?: string,
    fileAccessScope: FileAccessScope = { mode: 'selected_folder' }
  ): Promise<{ conversation_id: string; command_handled?: boolean }> {
    return this.command('chat', {
      conversation_id: conversationId ?? '',
      content,
      attachments,
      execution_mode: executionMode,
      project_path: projectPath,
      file_access_scope: fileAccessScope
    })
  }

  setFileAccessScope(
    conversationId: string,
    fileAccessScope: FileAccessScope
  ): Promise<{ applied: boolean; file_access_scope: FileAccessScope }> {
    return this.command('set_file_access_scope', {
      conversation_id: conversationId,
      file_access_scope: fileAccessScope
    })
  }

  prepareVoice(): Promise<{ ready: boolean }> {
    if (!this.voicePreparation) {
      this.voicePreparation = this.command<{ ready: boolean }>('prepare_voice', {}, 600_000)
        .finally(() => { this.voicePreparation = null })
    }
    return this.voicePreparation
  }

  transcribe(audio: string): Promise<{ text: string }> {
    return this.command('transcribe', { audio }, 600_000)
  }

  setExecutionMode(conversationId: string, executionMode: ExecutionMode): Promise<unknown> {
    return this.command('set_execution_mode', {
      conversation_id: conversationId,
      execution_mode: executionMode
    })
  }

  approvePlan(
    planId: string,
    version: number,
    planHash: string
  ): Promise<{ plan: Record<string, unknown>; run: CollieRun }> {
    return this.command('approve_plan', {
      plan_id: planId,
      version,
      plan_hash: planHash
    })
  }

  changePlan(conversationId: string, runId: string): Promise<ChangePlanResult> {
    // `id` is reserved for the authenticated command envelope generated by command().
    return this.command('change_plan', { conversation_id: conversationId, run_id: runId })
  }

  branchConversation(request: BranchRequest): Promise<{
    conversation: Conversation
    copied_count: number
    omitted_count: number
  }> {
    return this.command('branch_conversation', { ...request }, 315_000)
  }

  listConversations(): Promise<{ conversations: Conversation[]; branching_enabled?: boolean }> {
    return this.command('list_conversations')
  }

  listThings(conversationId: string): Promise<{ things: Thing[] }> {
    return this.command('list_things', { conversation_id: conversationId })
  }

  readChatContext(conversationId: string, targetId: string): Promise<{ conversation_id: string; captured_at: string }> {
    return this.command('cross_session_read', { conversation_id: conversationId, target_id: targetId })
  }

  getMessages(conversationId: string): Promise<{ messages: CollieMessage[] }> {
    return this.command('get_messages', { conversation_id: conversationId })
  }


  getActiveTask(conversationId: string): Promise<{ task: TaskState | null }> {
    return this.command('get_active_task', { conversation_id: conversationId })
  }

  listVersions(opts?: {
    artifact_type?: string
    artifact_key?: string
    limit?: number
  }): Promise<{ versions: ArtifactVersion[] }> {
    return this.command('list_versions', opts ?? {})
  }

  rollbackArtifact(versionId: string): Promise<RollbackArtifactResult> {
    return this.command('rollback_artifact', { version_id: versionId })
  }

  /** One-tap undo of local file changes made in a conversation. */
  undoFileChanges(
    conversationId: string,
    entryIds?: string[]
  ): Promise<{
    undone: Array<{ id: string; path: string }>
    errors: Array<{ id: string; path: string; message: string }>
  }> {
    return this.command('undo_file_changes', {
      conversation_id: conversationId,
      entry_ids: entryIds ?? []
    })
  }

  /** Manual trigger: run one Dream consolidation pass (Settings -> Memory). */
  runDream(): Promise<{
    changed: boolean
    reason?: string
    pending?: boolean
    version_id?: string | null
    diff?: string
    cursor?: string
    message?: string
  }> {
    return this.command('run_dream', {})
  }

  /** Pending Dream proposal state (Settings -> Memory self-review section). */
  getDreamPending(): Promise<{
    pending: boolean
    diff_text?: string | null
    created_at?: string | null
  }> {
    return this.command('get_dream_pending', {})
  }

  /** Approve the pending Dream proposal: re-validated, applied, versioned. */
  applyDreamProposal(): Promise<{
    applied: boolean
    reason?: string
    version_id?: string | null
    diff_text?: string
  }> {
    return this.command('apply_dream_proposal', {})
  }

  /** Dismiss the pending Dream proposal without applying it. */
  dismissDreamProposal(): Promise<{ dismissed: boolean }> {
    return this.command('dismiss_dream_proposal', {})
  }

  /** Recent memory writes (kind/subject/action/value), newest first. */
  getMemoryJournal(limit = 50): Promise<{ entries: MemoryJournalEntry[] }> {
    return this.command('get_memory_journal', { limit })
  }

  /** Manual trigger: run one Gardener pass (evidence -> suggestions). */
  runGardener(): Promise<{
    suggestions: GardenerSuggestion[]
    rejected?: Array<{ reason: string; artifact_type: string; artifact_key: string }>
    message?: string
  }> {
    return this.command('run_gardener', {})
  }

  /** Approve one suggestion: re-validated, applied, versioned (undoable). */
  applyGardenerSuggestion(
    suggestion: GardenerSuggestion
  ): Promise<{
    applied: boolean
    no_change?: boolean
    version_id?: string | null
    diff_text?: string
    artifact_type: string
    artifact_key: string
  }> {
    return this.command('apply_gardener_suggestion', { suggestion })
  }

  stopConversation(
    conversationId: string
  ): Promise<{
    stopped: boolean
    cancelled_subagents: number
    cancelled_approvals: number
  }> {
    return this.command('stop', { conversation_id: conversationId })
  }

  steerConversation(conversationId: string, content: string): Promise<{ accepted: boolean }> {
    return this.command('steer', { conversation_id: conversationId, content })
  }

  newConversation(title = 'New chat'): Promise<Conversation> {
    return this.command('new_conversation', { title })
  }

  getStarterConversation(conversationId?: string | null): Promise<{
    conversation: Conversation
    greeted: boolean
  }> {
    return this.command('get_starter_conversation', {
      conversation_id: conversationId ?? ''
    })
  }

  getProviderCatalogue(): Promise<{
    providers: CatalogueProvider[]
    snapshot: {
      schema_version?: number
      generated_at?: string
      source_url?: string
      source_sha256?: string
      source_providers_count?: number
    }
    refresh: {
      available: boolean
      version?: string
      sha256?: string
      refreshed_at?: string
    }
  }> {
    return this.command('get_provider_catalogue')
  }

  refreshProviderCatalogue(url?: string): Promise<{
    refreshed: boolean
    error?: string
    version?: string
    sha256?: string
    refreshed_at?: string
    providers_count?: number
  }> {
    return this.command('refresh_provider_catalogue', { url })
  }

  detectProviderForKey(apiKey: string): Promise<{
    detected: boolean
    provider_id: string | null
    reason?: string
    candidates?: string[]
  }> {
    return this.command('detect_provider_for_key', { api_key: apiKey })
  }

  detectModels(
    apiBase: string,
    protocol: 'openai' | 'anthropic' = 'openai',
    apiKey?: string
  ): Promise<{ detected: boolean; error?: string | null; models: string[] }> {
    return this.command('detect_models', {
      api_base: apiBase,
      protocol,
      api_key: apiKey
    })
  }

  detectLocalModels(): Promise<{ available: boolean; models: string[] }> {
    return this.command('detect_local_models')
  }

  renameConversation(conversationId: string, title: string): Promise<unknown> {
    return this.command('rename_conversation', { conversation_id: conversationId, title })
  }

  deleteConversation(conversationId: string): Promise<unknown> {
    return this.command('delete_conversation', { conversation_id: conversationId })
  }

  getStatus(timeoutMs = 120_000): Promise<RuntimeStatus> {
    return this.command('get_status', {}, timeoutMs)
  }

  /** Lightweight roster for poll-heavy surfaces (Agents tab live section). */
  getSubagentActivity(timeoutMs = 5_000): Promise<{
    active_agents: ActiveAgent[]
    recent_agents: ActiveAgent[]
  }> {
    return this.command('get_subagent_activity', {}, timeoutMs)
  }

  getUsageDashboard(): Promise<UsageDashboard> {
    return this.command('get_usage_dashboard')
  }

  getSettings(): Promise<{ settings: Record<string, unknown> }> {
    return this.command('get_settings')
  }

  setApprovalPreset(preset: ApprovalPreset): Promise<{ preset: ApprovalPreset }> {
    return this.command('set_approval_preset', { preset })
  }

  setApiKey(provider: string, key: string): Promise<unknown> {
    return this.command('set_api_key', { provider, key })
  }

  upsertProvider(provider: {
    provider_id: string
    name: string
    auth_type: string
    model?: string | null
    runtime_name?: string | null
    protocol?: 'openai' | 'anthropic'
    api_base?: string | null
    secret_name?: string | null
    is_default?: boolean
  }): Promise<{ provider: ProviderInfo }> {
    return this.command('upsert_provider', provider)
  }

  activateProvider(
    providerId: string
  ): Promise<ProviderCandidateResult> {
    return this.command('activate_provider', { provider_id: providerId }, 60_000)
  }

  configureProviderCandidate(candidate: ProviderCandidate): Promise<ProviderCandidateResult> {
    return this.command('configure_provider_candidate', { ...candidate }, 60_000)
  }

  finalizeProviderCandidate(transactionId: string): Promise<{ finalized: boolean }> {
    return this.command('finalize_provider_candidate', { transaction_id: transactionId })
  }

  rollbackProviderCandidate(
    transactionId: string
  ): Promise<{ rolled_back: boolean; rollback_error?: string | null }> {
    return this.command('rollback_provider_candidate', { transaction_id: transactionId }, 60_000)
  }

  deleteProvider(
    providerId: string
  ): Promise<{ deleted: boolean; default_provider?: ProviderInfo | null }> {
    return this.command('delete_provider', { provider_id: providerId }, 60_000)
  }

  oauthLogin(provider: 'chatgpt'): Promise<{ signed_in: boolean }> {
    return this.command('oauth_login', { provider }, 300_000)
  }

  cancelOAuthLogin(provider: 'chatgpt'): Promise<{ cancelled: boolean }> {
    return this.command('cancel_oauth', { provider })
  }

  oauthLogout(provider: 'chatgpt' | 'claude'): Promise<{ signed_in: boolean }> {
    return this.command('oauth_logout', { provider })
  }

  authStatus(provider: 'chatgpt'): Promise<{ signed_in: boolean }> {
    return this.command('auth_status', { provider })
  }

  configure(): Promise<{ configured: boolean; model?: string; error?: string }> {
    return this.command('configure', {}, 60_000)
  }

  readFile(path: string): Promise<{ content: string }> {
    return this.command('read_file', { path })
  }

  writeFile(
    path: string,
    content: string
  ): Promise<{ saved: boolean; version_id?: string | null; diff_text?: string | null }> {
    return this.command('write_file', { path, content })
  }

  listAutomations(): Promise<{ automations: CollieAutomation[] }> {
    return this.command('list_automations')
  }

  toggleAutomation(automationId: string, enabled: boolean): Promise<{ toggled: boolean }> {
    return this.command('toggle_automation', { automation_id: automationId, enabled })
  }

  createAutomation(
    description: string,
    name?: string,
    timezone?: string
  ): Promise<{ automation: CollieAutomation }> {
    return this.command('create_automation', { description, name, timezone })
  }

  updateAutomation(
    automationId: string,
    description: string,
    name?: string,
    timezone?: string
  ): Promise<{ automation: CollieAutomation }> {
    return this.command('update_automation', { automation_id: automationId, description, name, timezone })
  }

  deleteAutomation(automationId: string): Promise<{ deleted: boolean }> {
    return this.command('delete_automation', { automation_id: automationId })
  }

  listRoutines(): Promise<{ routines: CollieAutomation[] }> {
    return this.command('list_routines')
  }

  updateRoutineTimezone(routineId: string, timezone: string): Promise<{ routine: CollieAutomation }> {
    return this.command('update_routine', { routine_id: routineId, updates: { timezone } })
  }

  createRoutineFromPlan(
    planId: string,
    version: number,
    planHash: string,
    scheduleDescription: string,
    timezone: string
  ): Promise<{ routine: CollieAutomation }> {
    return this.command('create_routine', {
      plan_id: planId,
      version,
      plan_hash: planHash,
      schedule_description: scheduleDescription,
      timezone
    })
  }

  pauseRoutine(routineId: string): Promise<{ routine: CollieAutomation }> {
    return this.command('pause_routine', { routine_id: routineId })
  }

  resumeRoutine(routineId: string): Promise<{ routine: CollieAutomation }> {
    return this.command('resume_routine', { routine_id: routineId })
  }

  runRoutineNow(routineId: string): Promise<{ run: CollieRun }> {
    return this.command('run_routine_now', { routine_id: routineId })
  }

  listRoutineRuns(routineId: string): Promise<{ runs: CollieRun[] }> {
    return this.command('list_routine_runs', { routine_id: routineId })
  }

  retryRoutineRun(runId: string): Promise<{ run: CollieRun }> {
    return this.command('retry_routine_run', { run_id: runId })
  }

  listPendingApprovals(): Promise<{ approvals: ApprovalRequest[] }> {
    return this.command('list_pending_approvals')
  }

  resolveApproval(
    approvalId: string,
    resolution: 'allow_once' | 'allow_run' | 'allow_scope' | 'reject',
    scopeType?: string,
    scopeValue?: string
  ): Promise<{ approval: ApprovalRequest }> {
    return this.command('resolve_approval', {
      approval_id: approvalId,
      resolution,
      scope_type: scopeType,
      scope_value: scopeValue
    })
  }

  listApprovalRules(): Promise<{ rules: ApprovalRule[] }> {
    return this.command('list_approval_rules')
  }

  deleteApprovalRule(ruleId: string): Promise<{ deleted: boolean }> {
    return this.command('delete_approval_rule', { rule_id: ruleId })
  }

  approveAllForRun(runId: string): Promise<{ rule: ApprovalRule }> {
    return this.command('approve_all_for_run', { run_id: runId })
  }

  searchMessages(query: string): Promise<{ results: Array<CollieMessage> }> {
    return this.command('search_messages', { query })
  }

  exportData(): Promise<{ path: string }> {
    return this.command('export_data', {}, 60_000)
  }

  clearAllData(): Promise<ClearAllDataResult> {
    return this.command('clear_all_data', { confirm: true })
  }

  listSubagents(): Promise<{ subagents: Subagent[]; starters: SubagentStarter[] }> {
    return this.command('list_subagents')
  }

  createSubagent(
    name: string,
    description: string,
    systemPrompt?: string,
    executionPosture: 'read_only' | 'inherit' = 'read_only'
  ): Promise<{ subagent: Subagent; prompt_written_by_collie: boolean }> {
    // Collie may ask the model to write the prompt — allow a slow round trip.
    return this.command(
      'create_subagent',
      {
        name,
        description,
        system_prompt: systemPrompt ?? '',
        execution_posture: executionPosture
      },
      120_000
    )
  }

  updateSubagent(
    subagentId: string,
    updates: {
      name?: string
      description?: string
      system_prompt?: string
      execution_posture?: 'read_only' | 'inherit'
    }
  ): Promise<{ subagent: Subagent }> {
    return this.command('update_subagent', { subagent_id: subagentId, ...updates })
  }

  deleteSubagent(subagentId: string): Promise<{ deleted: boolean }> {
    return this.command('delete_subagent', { subagent_id: subagentId })
  }

  listSkills(): Promise<{ skills: CollieSkill[]; deleted?: string[]; pending?: { name: string; action: string }[]; problems?: { name: string; message: string }[] }> {
    return this.command('list_skills')
  }

  listCommands(): Promise<CommandCatalog> {
    return this.command('list_commands')
  }

  getSkill(name: string): Promise<{ skill: CollieSkill }> {
    return this.command('get_skill', { name })
  }

  getSkillEditor(name: string): Promise<{ skill: CollieSkill }> {
    return this.command('get_skill_editor', { name })
  }

  manageSkill(change: { name: string; action: 'edit' | 'delete' | 'reset' | 'enable' | 'disable' | 'restore' | 'version'; revision?: string; content?: string; version?: number }): Promise<{ pending: boolean }> {
    return this.command('manage_skill', change)
  }

  listServices(): Promise<{ services: ServiceInfo[] }> {
    return this.command('list_services')
  }

  connectService(
    serviceId: string,
    credentials?: Record<string, string>
  ): Promise<{ service_id: string; status: string; reconfigured?: boolean }> {
    // OAuth services block on a browser round trip — give them 5 minutes.
    return this.command('connect_service', { service_id: serviceId, credentials }, 300_000)
  }

  disconnectService(serviceId: string): Promise<{ service_id: string; status: string }> {
    return this.command('disconnect_service', { service_id: serviceId })
  }

  listConnectorCatalog(): Promise<{ connectors: ConnectorCatalogItem[] }> {
    return this.command('list_connector_catalog')
  }

  listConnectorConnections(): Promise<{ connections: ConnectorConnection[] }> {
    return this.command('list_connector_connections')
  }

  validateConnectorDefinition(
    definition: ConnectorDefinitionInput
  ): Promise<ConnectorDefinitionValidation> {
    return this.command('validate_connector_definition', { definition })
  }

  saveConnectorDefinition(
    definition: ConnectorDefinitionInput
  ): Promise<ConnectorOperationResult> {
    return this.command('save_connector_definition', { definition })
  }

  beginDefinitionAuth(
    definitionId: string,
    displayName?: string
  ): Promise<ConnectorOperationResult> {
    return this.command(
      'begin_definition_auth',
      { definition_id: definitionId, display_name: displayName, origin: 'connectors_ui' },
      300_000
    )
  }

  beginConnectorAuth(
    providerId: string,
    replaceConnectionId?: string
  ): Promise<{
    provider_id: string
    connection_id: string
    status: string
    reconfigured?: boolean
    flow_id?: string
  }> {
    return this.command(
      'begin_connector_auth',
      {
        provider_id: providerId,
        origin: 'connectors_ui',
        replace_connection_id: replaceConnectionId
      },
      300_000
    )
  }

  cancelConnectorAuth(
    connectionId: string,
    operationId?: string,
    operationRevision?: number
  ): Promise<ConnectorOperationResult & { cancelled: boolean }> {
    return this.command('cancel_connector_auth', {
      connection_id: connectionId,
      operation_id: operationId,
      operation_revision: operationRevision
    })
  }

  reconnectConnector(
    connectionId: string,
    operationRevision?: number
  ): Promise<ConnectorOperationResult> {
    return this.command(
      'reconnect_connector',
      { connection_id: connectionId, operation_revision: operationRevision },
      300_000
    )
  }

  testConnector(
    connectionId: string,
    operationRevision?: number
  ): Promise<{ connection: ConnectorConnection }> {
    return this.command('test_connector', {
      connection_id: connectionId,
      operation_revision: operationRevision
    })
  }

  updateConnector(
    connectionId: string,
    patch: {
      display_name?: string
      enabled_capabilities?: string[]
      enabled_tools?: string[]
      approval_preference?: string
    }
  ): Promise<{ connection: ConnectorConnection }> {
    return this.command('update_connector', { connection_id: connectionId, ...patch })
  }

  removeConnector(
    connectionId: string,
    operationRevision?: number
  ): Promise<{
    connection_id: string
    status: string
    remote_revocation: RemoteRevocationStatus
    reconfigured?: boolean
  }> {
    return this.command('remove_connector', {
      connection_id: connectionId,
      operation_revision: operationRevision,
      origin: 'connectors_ui'
    })
  }

  listConnectorTools(
    connectionId: string,
    query?: string,
    limit = 50
  ): Promise<ConnectorToolInspection> {
    return this.command('list_connector_tools', { connection_id: connectionId, query, limit })
  }

  getMessengers(): Promise<{ messengers: MessengerInfo[] }> {
    return this.command('get_messengers')
  }

  setMessenger(
    messenger: string,
    updates: { enabled?: boolean; deliver_automations?: boolean }
  ): Promise<{ messengers: MessengerInfo[] }> {
    return this.command('set_messenger', { messenger, ...updates }, 60_000)
  }

  setMessengerSecret(messenger: string, key: string, value: string): Promise<unknown> {
    return this.command('set_messenger_secret', { messenger, key, value })
  }

  approvePairing(
    code: string
  ): Promise<{ approved: boolean; messenger: string; confirmed: boolean }> {
    return this.command('approve_pairing', { code })
  }

  denyPairing(code: string): Promise<{ denied: boolean }> {
    return this.command('deny_pairing', { code })
  }

  revokeMessengerSender(messenger: string, senderId: string): Promise<{ revoked: boolean }> {
    return this.command('revoke_messenger_sender', { messenger, sender_id: senderId })
  }
}

export const collieClient = new CollieClient(3818)
