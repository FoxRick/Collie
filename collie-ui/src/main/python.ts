import { profileRecoveryMessage } from '../shared/recovery'
import { ChildProcess, spawn } from 'child_process'
import { randomBytes } from 'crypto'
import { existsSync } from 'fs'
import { join, resolve } from 'path'
import { configureWindowsNode, coreArguments, inspectDevPythonEnvironment } from './python-environment'
import { resetSecretsConsumption } from './secrets'
import { keychainAddress } from './keychain-server'
import {
  coreExitError,
  LineBuffer,
  parseCoreProtocolLine,
  RestartBudget
} from './core-supervision'
import { freeLoopbackPort, resolveCorePort } from './core-port'
import { terminateProcessTree } from './process-tree'
import { isPreviewEnvironment } from './preview-profile'
import { runtimeAccountId } from './runtime-access'

const IPC_PORT = Number(process.env.COLLIE_IPC_PORT || 3818)

// Per-boot secret handed to the core out-of-band. It lives ONLY here in the
// main process — it is used to spawn the core (env) and to authenticate the
// main-process broker's WebSocket (core-client.ts). It is NEVER sent to the
// renderer, so no renderer compromise can open a socket that drives the core.
export const ipcToken = randomBytes(32).toString('hex')
/** Separate capability for account/device binding; never exposed to the renderer. */
export const collaborationIdentityBindToken = randomBytes(32).toString('hex')

// This build always launches the upstream wheel, even during checkout cleanup.
export function expectedEngineSource(): 'upstream' | 'vendored' {
  return 'upstream'
}

let spawnGeneration = 0
let child: ChildProcess | null = null
let state: 'stopped' | 'starting' | 'running' | 'failed' = 'stopped'
let lastError = ''
let readyPort: number | null = null
/** The port this boot asked the core for; replaced once the core reports its own. */
let activePort = IPC_PORT
let respawnTimer: NodeJS.Timeout | null = null
let healthyTimer: NodeJS.Timeout | null = null

const coreReadyListeners = new Set<() => void>()

/** Subscribe to the first 'ready' of each core spawn (fires again on respawn). */
export function onCoreReady(listener: () => void): () => void {
  coreReadyListeners.add(listener)
  return () => {
    coreReadyListeners.delete(listener)
  }
}

const MAX_ABNORMAL_EXITS = 3
const RESPAWN_DELAY_MS = 3000
const EXIT_DRAIN_MS = 1000
const HEALTHY_WINDOW_MS = 5 * 60 * 1000
const restartBudget = new RestartBudget(MAX_ABNORMAL_EXITS, HEALTHY_WINDOW_MS)

export function coreState(): {
  state: string
  port: number
  /** Redacted — the per-boot token never leaves the main process. */
  token: string
  error: string
} {
  // The token field is kept for shape compatibility (preload + renderer
  // mocks reference it), but it is ALWAYS empty here. The real ipcToken lives
  // only in the main process and is consumed by core-client.ts's broker.
  return { state, port: readyPort ?? activePort, token: '', error: lastError }
}

function bundledPythonCandidates(): string[] {
  const res = process.resourcesPath
  return [
    join(res, 'collie-core', 'python', 'python.exe'),
    join(res, 'collie-core', 'python', 'bin', 'python3')
  ]
}

function bundledMcpRuntime(isDev: boolean): string {
  return isDev
    ? resolve(__dirname, '../../..', 'collie-ui', '.electron-bundle', 'mcp-runtime')
    : join(process.resourcesPath, 'mcp-runtime')
}

export function findPython(isDev: boolean): string | null {
  if (isDev) {
    return inspectDevPythonEnvironment(resolve(__dirname, '../../..')).python
  }
  return bundledPythonCandidates().find((p) => existsSync(p)) ?? null
}

export function coreRoot(isDev: boolean): string {
  return isDev
    ? resolve(__dirname, '../../..', 'collie-core')
    : join(process.resourcesPath, 'collie-core')
}

export async function spawnCore(isDev: boolean, previewRoot: string | null): Promise<void> {
  const accountId = runtimeAccountId()
  if (!accountId || child) return
  lastError = ''
  const generation = ++spawnGeneration
  const python = findPython(isDev)
  if (!python) {
    state = 'failed'
    lastError = isDev
      ? inspectDevPythonEnvironment(resolve(__dirname, '../../..')).error
      : 'Python core not found next to the app.'
    console.error(lastError)
    return
  }

  // A fresh core process gets one chance to collect the stored secrets.
  resetSecretsConsumption()

  const cwd = coreRoot(isDev)

  // Environment hygiene: never leak dev-machine Python paths into the core,
  // and put the bundled Node runtime first on PATH so Node MCP servers work
  // in the packaged app.
  const env: NodeJS.ProcessEnv = { ...process.env }
  // Windows resolves environment names case-insensitively. Discard every
  // inherited spelling before supplying the host-verified owner. Device
  // binding still goes through the protected collaboration bridge.
  for (const key of Object.keys(env)) {
    if (/^COLLIE_(ACCOUNT|DEVICE)_ID$/i.test(key)) delete env[key]
  }
  let preview: boolean
  try {
    preview = isPreviewEnvironment(env, previewRoot)
    if (isDev && !preview) throw new Error('Development requires an isolated profile.')
  } catch {
    state = 'failed'
    lastError = 'Collie could not verify the selected profile. Restart the app.'
    return
  }
  if (preview) {
    // Dependencies may consult the OS home even when Collie uses COLLIE_HOME.
    env.HOME = env.USERPROFILE = env.COLLIE_HOME
  }
  delete env.PYTHONPATH
  delete env.PYTHONHOME
  delete env.VIRTUAL_ENV
  if (process.platform === 'win32') {
    const stagedCore = resolve(bundledMcpRuntime(isDev), '..', 'collie-core')
    if (!isDev || existsSync(stagedCore)) {
      try {
        await configureWindowsNode(env, stagedCore)
      } catch {
        if (generation !== spawnGeneration) return
        state = 'failed'
        lastError = 'I could not verify the bundled Node runtime. Please repair Collie.'
        return
      }
      if (generation !== spawnGeneration || runtimeAccountId() !== accountId) return
    }
  } else {
    const bin = join(bundledMcpRuntime(isDev), 'node', 'bin')
    if (existsSync(join(bin, 'node'))) env.PATH = bin + ':' + (env.PATH ?? '')
  }

  // A leftover process — usually a core from a session that crashed — can still
  // own the configured port. Ask for a free one rather than failing every
  // respawn against the same collision until the restart budget is spent.
  const port = preview
    ? await freeLoopbackPort()
    : await resolveCorePort(IPC_PORT).catch(() => IPC_PORT)
  if (generation !== spawnGeneration || runtimeAccountId() !== accountId) return
  activePort = port
  if (!preview && activePort !== IPC_PORT) {
    console.warn(`[core] port ${IPC_PORT} is unavailable; starting the core on ${activePort}`)
  }

  state = 'starting'
  readyPort = null
  if (healthyTimer) {
    clearTimeout(healthyTimer)
    healthyTimer = null
  }
  // Hand the OS keychain bridge to the core when one is available so the
  // connector catalog can enable OAuth routes on macOS/Linux. Two env vars
  // face a localhost endpoint guarded by the per-boot bearer token; absent
  // these the core keeps the routes honestly gated to coming-soon.
  const keychain = keychainAddress()
  const spawnedChild = spawn(
    python,
    coreArguments(activePort),
    {
      cwd,
      env: {
        ...env,
        COLLIE_ACCOUNT_ID: accountId,
        COLLIE_IPC_PORT: String(activePort),
        COLLIE_TIMEZONE: Intl.DateTimeFormat().resolvedOptions().timeZone,
        COLLIE_IPC_TOKEN: ipcToken,
        COLLIE_IDENTITY_BIND_TOKEN: collaborationIdentityBindToken,
        COLLIE_PRODUCT_METRICS: isDev || preview ? '0' : '1',
        COLLIE_MCP_RUNTIME_ROOT: bundledMcpRuntime(isDev),
        ...(keychain
          ? {
              COLLIE_KEYCHAIN_PORT: String(keychain.port),
              COLLIE_KEYCHAIN_TOKEN: keychain.token
            }
          : {})
      },
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      // A group leader on POSIX, so stopping the core can reach the MCP servers
      // it spawned instead of orphaning them.
      detached: process.platform !== 'win32'
    }
  )
  child = spawnedChild

  const stdoutLines = new LineBuffer()
  const stderrLines = new LineBuffer()
  let finished = false
  let drainTimer: NodeJS.Timeout | undefined
  let readySeen = false
  let processError = ''
  let recovery: string | undefined

  const handleLine = (line: string, source: 'stdout' | 'stderr'): void => {
    if (generation !== spawnGeneration || runtimeAccountId() !== accountId) return
    const trimmed = line.trim()
    if (!trimmed || recovery) return
    const message = parseCoreProtocolLine(trimmed)
    if (message.kind === 'fatal' && state !== 'stopped') {
      if (source === 'stdout' && !readySeen) recovery = profileRecoveryMessage(message.error)
      processError = recovery ?? message.error
      state = 'failed'
      lastError = processError
      return
    }
    console.log(`[core] ${trimmed}`)
    if (source !== 'stdout' || state !== 'starting' || message.kind !== 'ready') return
    if (message.port !== null) readyPort = message.port
    state = 'running'
    if (readySeen) return
    readySeen = true
    restartBudget.markReady(Date.now())
    healthyTimer = setTimeout(() => {
      healthyTimer = null
      if (child === spawnedChild && state === 'running') {
        restartBudget.decayAfterSustainedHealth(Date.now())
      }
    }, HEALTHY_WINDOW_MS)
    for (const listener of coreReadyListeners) listener()
  }

  const flushOutput = (): void => {
    for (const line of stdoutLines.flush()) handleLine(line, 'stdout')
    for (const line of stderrLines.flush()) handleLine(line, 'stderr')
  }

  const finish = (code: number | null, error = ''): void => {
    clearTimeout(drainTimer)
    if (finished || generation !== spawnGeneration) return
    finished = true
    // A buffered READY must never start the broker or secret push after exit.
    const intentional = state === 'stopped'
    if (!intentional) state = 'failed'
    flushOutput()
    if (healthyTimer) {
      clearTimeout(healthyTimer)
      healthyTimer = null
    }
    if (child === spawnedChild) child = null
    // A profile lock or migration failure needs user action, not a restart loop.
    if (recovery) return
    const shouldRespawn = restartBudget.recordExit(code, intentional, Date.now())
    if (intentional) return
    if (error) processError = error
    lastError = coreExitError(code, processError)
    if (shouldRespawn && !respawnTimer) {
      respawnTimer = setTimeout(() => {
        respawnTimer = null
        if (state === 'failed' && runtimeAccountId() === accountId) void spawnCore(isDev, previewRoot)
      }, RESPAWN_DELAY_MS)
    }
  }

  // A failed spawn (missing DLL, bad python path) raises 'error' — without a
  // listener it would crash the whole Electron main process.
  spawnedChild.on('error', (error) => {
    console.error('[core] spawn failed', error)
    finish(null, error.message || 'Core failed to start.')
  })

  spawnedChild.stdout?.on('data', (data: Buffer) => {
    if (finished) return
    for (const line of stdoutLines.push(data)) {
      handleLine(line, 'stdout')
    }
  })
  spawnedChild.stderr?.on('data', (data: Buffer) => {
    if (finished) return
    for (const line of stderrLines.push(data)) {
      handleLine(line, 'stderr')
    }
  })

  spawnedChild.on('exit', (code) => {
    if (finished || generation !== spawnGeneration) return
    console.log(`[core] exited with code ${code}`)
    if (readySeen || recovery) return finish(code)
    // Node can deliver the last part of a profile failure between exit and
    // close. Block connections immediately, but defer the retry decision.
    state = 'failed'
    lastError = coreExitError(code, processError)
    // A descendant holding an inherited pipe must not stall recovery forever.
    drainTimer = setTimeout(() => finish(code), EXIT_DRAIN_MS)
    drainTimer.unref()
  })
  spawnedChild.once('close', (code) => finish(code))
}

export async function stopCore(): Promise<void> {
  // Set the state first: the exit handler treats a 'stopped' core as an
  // intentional shutdown and will not spend the restart budget or respawn.
  spawnGeneration += 1
  state = 'stopped'
  readyPort = null
  if (respawnTimer) {
    clearTimeout(respawnTimer)
    respawnTimer = null
  }
  if (healthyTimer) {
    clearTimeout(healthyTimer)
    healthyTimer = null
  }
  const stopping = child
  child = null
  if (stopping) await terminateProcessTree(stopping)
}
