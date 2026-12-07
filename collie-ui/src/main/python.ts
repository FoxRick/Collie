import { ChildProcess, spawn } from 'child_process'
import { randomBytes } from 'crypto'
import { existsSync } from 'fs'
import { join, resolve } from 'path'
import { inspectDevPythonEnvironment } from './python-environment'
import { resetSecretsConsumption } from './secrets'
import { keychainAddress } from './keychain-server'
import {
  coreExitError,
  LineBuffer,
  parseCoreProtocolLine,
  RestartBudget
} from './core-supervision'
import { resolveCorePort } from './core-port'
import { terminateProcessTree } from './process-tree'
import { canUseRuntime } from './runtime-access'

const IPC_PORT = Number(process.env.COLLIE_IPC_PORT || 3818)

// Per-boot secret handed to the core out-of-band. It lives ONLY here in the
// main process — it is used to spawn the core (env) and to authenticate the
// main-process broker's WebSocket (core-client.ts). It is NEVER sent to the
// renderer, so no renderer compromise can open a socket that drives the core.
export const ipcToken = randomBytes(32).toString('hex')
/** Separate capability for account/device binding; never exposed to the renderer. */
export const collaborationIdentityBindToken = randomBytes(32).toString('hex')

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

export async function spawnCore(isDev: boolean): Promise<void> {
  if (!canUseRuntime() || child) return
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
  const env: NodeJS.ProcessEnv = { ...process.env, PYTHONUNBUFFERED: '1' }
  delete env.PYTHONPATH
  delete env.PYTHONHOME
  delete env.VIRTUAL_ENV
  const nodeDir = join(bundledMcpRuntime(isDev), 'node')
  const nodeExecutable = join(
    nodeDir,
    process.platform === 'win32' ? 'node.exe' : join('bin', 'node')
  )
  if (existsSync(nodeExecutable)) {
    const nodePathDir = process.platform === 'win32' ? nodeDir : join(nodeDir, 'bin')
    env.PATH = `${nodePathDir}${process.platform === 'win32' ? ';' : ':'}${env.PATH ?? ''}`
  }

  // A leftover process — usually a core from a session that crashed — can still
  // own the configured port. Ask for a free one rather than failing every
  // respawn against the same collision until the restart budget is spent.
  const port = await resolveCorePort(IPC_PORT).catch(() => IPC_PORT)
  if (!canUseRuntime() || generation !== spawnGeneration) return
  activePort = port
  if (activePort !== IPC_PORT) {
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
    ['-m', 'collie_core.runtime', '--port', String(activePort)],
    {
      cwd,
      env: {
        ...env,
        COLLIE_IPC_PORT: String(activePort),
        COLLIE_TIMEZONE: Intl.DateTimeFormat().resolvedOptions().timeZone,
        COLLIE_IPC_TOKEN: ipcToken,
        COLLIE_IDENTITY_BIND_TOKEN: collaborationIdentityBindToken,
        COLLIE_PRODUCT_METRICS: isDev ? '0' : '1',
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
  let readySeen = false
  let processError = ''

  const handleLine = (line: string, source: 'stdout' | 'stderr'): void => {
    const trimmed = line.trim()
    if (!trimmed) return
    console.log(`[core] ${trimmed}`)
    const message = parseCoreProtocolLine(trimmed)
    if (message.kind === 'fatal' && state !== 'stopped') {
      processError = message.error
      state = 'failed'
      lastError = message.error
      return
    }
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
    if (finished) return
    finished = true
    flushOutput()
    if (healthyTimer) {
      clearTimeout(healthyTimer)
      healthyTimer = null
    }
    const intentional = state === 'stopped'
    if (child === spawnedChild) child = null
    const shouldRespawn = restartBudget.recordExit(code, intentional, Date.now())
    if (intentional) return
    if (error) processError = error
    state = 'failed'
    lastError = coreExitError(code, processError)
    if (shouldRespawn && !respawnTimer) {
      respawnTimer = setTimeout(() => {
        respawnTimer = null
        if (state === 'failed') void spawnCore(isDev)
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
    for (const line of stdoutLines.push(data)) {
      handleLine(line, 'stdout')
    }
  })
  spawnedChild.stderr?.on('data', (data: Buffer) => {
    for (const line of stderrLines.push(data)) {
      handleLine(line, 'stderr')
    }
  })

  spawnedChild.on('exit', (code) => {
    console.log(`[core] exited with code ${code}`)
    finish(code)
  })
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
