import { stageInvite, pendingInvite, dismissInvite, copyInvite, previewInvite, joinInvite, revokeInvite } from './invite-links'
import { configurePreview, previewChannelAllowed, previewRequestAllowed } from './preview-profile'
import { browserFileAction } from './browser-files'
import { app, BrowserWindow, Menu, Tray, dialog, ipcMain, shell, nativeImage, powerMonitor, session } from 'electron'
import { randomUUID } from 'crypto'
import { desktopMenu, DesktopActionQueue } from './desktop-menu'
import { createTrayImage, shouldHideOnClose, shouldQuitWithoutWindows } from './tray-platform'
import type { DesktopMenuState } from '../shared/desktop-menu'
import { basename, extname, isAbsolute, join } from 'path'
import { homedir } from 'os'
import { pathToFileURL } from 'url'
import { appendFileSync, existsSync, mkdirSync, writeFileSync } from 'fs'
import { readFile as readFileAsync, realpath as realpathAsync, stat as statAsync } from 'fs/promises'
import { assertLocalWindowsFileAccessFolder } from './local-file-access'
import { spawnCore, stopCore, coreState, onCoreReady } from './python'
import { petEnabled, petRunning, setPetEnabled, spawnPet, stopPet } from './pet'
import { isAllowedPetCommand } from './petCommands'
import {
  thingOpen,
  thingRead,
  thingSaveCopy,
  thingShowInFolder
} from './things-files'
import {
  deleteSecret,
  finalizeSecretChange,
  listSecretProviders,
  rollbackSecretChange,
  saveSecret,
  secureStorageAvailable,
  stageSecretChange
} from './secrets'
import {
  coreSend,
  currentEngine,
  commandWithCore,
  connectCoreBroker,
  onCoreEvent,
  pushStoredSecretsToCore,
  stopCoreBroker,
  type CoreCommandFrame
} from './core-client'
import { startKeychainServer, stopKeychainServer } from './keychain-server'
import {
  getAccountState, signOut, startAccountSignIn, verifyStoredAccount, type VerifiedAccount
} from './account-auth'
import { canUseRuntime, requireRuntimeAccess, runtimeAccountId, setRuntimeAccess } from './runtime-access'
import { managedStatus } from './managed-inference'
import {
  beginSlackSenderLink, bootstrapCollaboration, changeSharedMessage, clearCollaborationIdentity, collaborationBackend, exportSharedArchive, importSharedArchive,
  downloadSharedFile, installSlack, listLocalArchives, listPrivateDrafts, listSharedFiles, openSharedSession, publishSharedDraft, reconcileCollaboration,
  runSharedPrivately, saveVerifiedArchive, selectSlackChannel, sendSharedMessage, setRoutineDelivery,
  startCollaborationReconciliation, stopCollaborationReconciliation, stopSessionRun, uploadSharedFile
} from './collaboration'
import { submitFeedback } from './feedback'
import {
  enableSync,
  getSyncStatus,
  listSnapshots,
  restoreFromDevice,
  uploadSnapshot
} from './cloud-sync'
import { flushMetrics, startHeartbeat, stopHeartbeat } from './install-heartbeat'
import { autoUpdater } from 'electron-updater'
import {
  ActiveWorkTracker,
  UpdateController,
  type ActiveWorkSnapshot
} from './updater-controller'
import {
  guardIpcHandler,
  isSafeExternalUrl,
  isTrustedIpcSender,
  isTrustedRendererUrl,
  shouldAllowAudioPermission
} from './renderer-security'
import { RendererRecoverySupervisor } from './renderer-recovery'
import {
  createCoreSettleMachine,
  sampleCoreSettle,
  DEFAULT_CORE_SETTLE_CONFIG,
  type CoreSettleState
} from './update-boot-settle'
import { readUpdateBootRecord } from './update-boot-record'
import {
  discardConnectorImportSecrets,
  previewConnectorImport,
  submitConnectorCredentials
} from './connector-credentials'

// Set both Chromium directories before requesting the single-instance lock,
// opening a session or reading account state. An invalid preview fails closed.
const preview = configurePreview(app, process.env, join(homedir(), '.collie'))
const pilot = preview?.authenticatedPilot === true
const offlinePreview = !!preview && !pilot
const windowTitle = pilot ? 'Collie Next Pilot' : preview ? 'Collie Next Preview' : 'Collie'

// A detached dev terminal can close stdout while Electron is still running.
// Treat that transport failure as harmless instead of surfacing an app error dialog.
function ignoreBrokenPipe(stream: NodeJS.WriteStream): void {
  stream.on('error', (error: NodeJS.ErrnoException) => {
    if (error.code === 'EPIPE') return
  })
}

ignoreBrokenPipe(process.stdout)
ignoreBrokenPipe(process.stderr)

/**
 * Crash breadcrumbs: when the main process dies hard (uncaught exception,
 * unhandled rejection) there is usually no Crashpad dump to diagnose from —
 * the window is simply gone and the Python core is orphaned on its port.
 * Record the failure to userData/crash-breadcrumbs.log before exiting so the
 * next incident has evidence, and quit cleanly (fires will-quit → stopCore)
 * instead of dying mid-state.
 */
function writeCrashBreadcrumb(kind: string, detail: string): void {
  try {
    const dir = app.getPath('userData')
    mkdirSync(dir, { recursive: true })
    appendFileSync(
      join(dir, 'crash-breadcrumbs.log'),
      `${new Date().toISOString()} ${kind}: ${detail}\n`
    )
  } catch {
    // Logging must never be the thing that crashes.
  }
}

/**
 * Backstop for the crash path. Quitting now tears the child processes down
 * asynchronously, and a child that ignores both signals must not keep a
 * crashed app alive.
 */
const SHUTDOWN_BACKSTOP_MS = 5000
let shutdownBackstop: NodeJS.Timeout | null = null

function armShutdownBackstop(): void {
  if (shutdownBackstop) return
  shutdownBackstop = setTimeout(() => process.exit(1), SHUTDOWN_BACKSTOP_MS)
  shutdownBackstop.unref()
}

function clearShutdownBackstop(): void {
  if (!shutdownBackstop) return
  clearTimeout(shutdownBackstop)
  shutdownBackstop = null
}

process.on('uncaughtException', (error) => {
  writeCrashBreadcrumb('uncaughtException', error?.stack || String(error))
  // Let the app exit on its own terms so will-quit stops the core cleanly.
  armShutdownBackstop()
  app.quit()
})

process.on('unhandledRejection', (reason) => {
  writeCrashBreadcrumb(
    'unhandledRejection',
    reason instanceof Error ? reason.stack || reason.message : String(reason)
  )
})

const isDev = !app.isPackaged
const devRendererUrl = process.env.ELECTRON_RENDERER_URL?.trim()
const packagedRendererPath = join(__dirname, '../renderer/index.html')
const trustedRendererUrl = isDev && devRendererUrl
  ? new URL(devRendererUrl).href
  : pathToFileURL(packagedRendererPath).href

// Durable record of "is an update pending / did the last one boot healthy".
const bootRecordPath = join(app.getPath('userData'), 'update-boot-record.json')

let mainWindow: BrowserWindow | null = null
let tray: Tray | null = null
let quitting = false
let desktopMenuState: DesktopMenuState = { conversations: [], activeId: null }
const desktopActions = new DesktopActionQueue((action) => {
  mainWindow?.webContents.send('collie:desktop-action', action)
})

function showMainWindow(): void {
  if (quitting) return
  if (!mainWindow || mainWindow.isDestroyed()) createWindow()
  const window = mainWindow
  if (!window || window.isDestroyed()) return
  if (window.isMinimized()) window.restore()
  window.show()
  window.focus()
}

function refreshTrayMenu(): void {
  if (preview) {
    tray?.setContextMenu(Menu.buildFromTemplate([
      { label: 'Open ' + windowTitle, click: showMainWindow },
      { label: 'Quit preview', click: () => app.quit() }
    ]))
    return
  }
  tray?.setContextMenu(Menu.buildFromTemplate(desktopMenu(
    desktopMenuState,
    showMainWindow,
    (action) => {
      showMainWindow()
      if (canUseRuntime()) desktopActions.dispatch(action)
      // Linux status-notifier hosts need the menu reapplied even when a click
      // restored the same checked state and the renderer's selection is unchanged.
      if (process.platform === 'linux') refreshTrayMenu()
    },
    () => app.quit()
  )))
}
const rendererRecoverySupervisor = new RendererRecoverySupervisor({
  reloadWindow: () => {
    // Re-check app state before acting: the timer may have outlived a quit
    // or the window it was scheduled for may have been replaced.
    if (quitting) return
    if (!mainWindow || mainWindow.isDestroyed()) {
      // A hard renderer/GPU crash can take the whole window frame down. The
      // app is still alive in the tray — recreate the window instead of
      // leaving an invisible app with a live core behind it.
      createWindow()
      return
    }
    mainWindow.webContents.reload()
  },
  scheduleReload: (fn, delayMs) => setTimeout(fn, delayMs),
  cancelReload: (handle) => {
    if (handle) clearTimeout(handle as NodeJS.Timeout)
  },
  showDialog: () => {
    dialog.showErrorBox(
      'Collie needs a restart',
      'The window crashed several times in a row. Please quit and reopen Collie — your chats and work are safe.'
    )
  },
  now: Date.now
})
let updateCheckTimer: NodeJS.Timeout | null = null
const activeWork = new ActiveWorkTracker()
const updates = new UpdateController(
  preview ? null : autoUpdater,
  app.getVersion(),
  app.isPackaged && !preview,
  activeWork,
  () => {
    quitting = true
  },
  preview ? null : bootRecordPath
)

function sendPetCommand(command: string): boolean {
  try {
    const dir = process.env.COLLIE_HOME?.trim() || join(homedir(), '.collie')
    mkdirSync(dir, { recursive: true })
    writeFileSync(
      join(dir, 'pet_command.json'),
      JSON.stringify({ command, ts: Date.now() / 1000 }),
      'utf8'
    )
    return true
  } catch {
    return false
  }
}

const ATTACHMENT_MIME: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.pdf': 'application/pdf',
  '.txt': 'text/plain',
  '.md': 'text/markdown',
  '.csv': 'text/csv',
  '.json': 'application/json',
  '.html': 'text/html',
  '.xml': 'application/xml',
  '.yaml': 'application/yaml',
  '.yml': 'application/yaml',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
}

interface SelectedAttachment {
  name: string
  mime: string
  size: number
  data_url: string
}

const gotLock = app.requestSingleInstanceLock()
if (!gotLock) {
  app.quit()
} else {
  let launchArgs = process.argv.slice(1)
  const receiveInvite = (args: string[]): void => {
    if (!app.isReady()) { launchArgs = args; return }
    if (!preview && args.some(stageInvite)) mainWindow?.webContents.send('account:invite-changed')
  }
  app.on('open-url', (event, url) => {
    event.preventDefault()
    receiveInvite([url])
    if (app.isReady() && mainWindow) showMainWindow()
  })
  app.on('second-instance', (_, args) => { receiveInvite(args); showMainWindow() })
  void app.whenReady().then(() => {
    // Keep side-by-side QA builds from taking over the installed app's links.
    if (app.isPackaged && !preview && process.platform === 'win32') {
      app.setAsDefaultProtocolClient('collie')
    }
    receiveInvite(launchArgs)
    launchArgs = []
  })
}

function appIconPath(): string {
  return isDev
    ? join(app.getAppPath(), 'build', 'icon.png')
    : join(process.resourcesPath, 'icon.png')
}

function createWindow(): void {
  // A pending reload belongs to the previous window (if any); a replacement
  // window must never be reloaded by a stale timer from its predecessor.
  rendererRecoverySupervisor.cancelPendingReload()
  const iconPath = appIconPath()
  mainWindow = new BrowserWindow({
    width: 1120,
    height: 780,
    minWidth: 760,
    minHeight: 520,
    show: true,
    center: true,
    title: windowTitle,
    icon: existsSync(iconPath) ? iconPath : undefined,
    backgroundColor: '#FAFAFA',
    autoHideMenuBar: true,
    webPreferences: {
      additionalArguments: offlinePreview ? ['--collie-isolated-preview'] : pilot ? ['--collie-authenticated-pilot'] : [],
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      // The preload only uses contextBridge + ipcRenderer, so the renderer
      // can run sandboxed (Electron's secure default).
      sandbox: true
    }
  })

  if (preview) mainWindow.on('page-title-updated', (event) => event.preventDefault())
  mainWindow.webContents.on('did-start-loading', () => desktopActions.setReady(false))
  mainWindow.on('closed', () => {
    desktopActions.setReady(false)
    mainWindow = null
  })

  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isTrustedRendererUrl(url, trustedRendererUrl)) {
      event.preventDefault()
    }
  })

  // Mic access (audio dictation) for the app's own window; deny everything
  // else (notifications are handled natively and do not need this).
  session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
    callback(
      shouldAllowAudioPermission(
        webContents,
        mainWindow?.webContents ?? null,
        permission,
        details,
        trustedRendererUrl
      )
    )
  })

  mainWindow.on('ready-to-show', () => { console.log('[window] ready-to-show'); mainWindow?.show() })
  mainWindow.on('show', () => console.log('[window] show event'))
  mainWindow.on('hide', () => console.log('[window] hide event'))
  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    desktopActions.setReady(false)
    console.error('[window] render-process-gone reason:', details.reason, 'exitCode:', details.exitCode)
    if (quitting) return
    rendererRecoverySupervisor.renderProcessGone(details.reason)
  })
  mainWindow.on('focus', () => {
    if (preview) return
    // Returning to the app is an acknowledgement that the user reviewed
    // the latest completion announcement.
    sendPetCommand('status:dismiss')
    void reconcileCollaboration().catch(() => undefined)
  })

  mainWindow.on('close', (e) => {
    // Minimize to tray instead of quitting (F009)
    if (!quitting && shouldHideOnClose(process.platform, tray !== null)) {
      e.preventDefault()
      mainWindow?.hide()
    }
    // A hidden or closing window must not be reloaded by a pending timer.
    rendererRecoverySupervisor.cancelPendingReload()
  })

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    // Aligned with `collie:open-external`: https only, no credentials.
    if (!preview && isSafeExternalUrl(url)) {
      shell.openExternal(url)
    }
    return { action: 'deny' }
  })

  if (isDev && devRendererUrl) {
    mainWindow.loadURL(trustedRendererUrl)
  } else {
    mainWindow.loadFile(packagedRendererPath)
  }
}

function createTray(): void {
  const path = appIconPath()
  const icon = createTrayImage(path)
  try {
    tray = new Tray(icon)
  } catch {
    return // tray is best-effort; some environments have none
  }
  tray.setToolTip(preview ? windowTitle : 'Collie — your personal AI, with a dog')
  refreshTrayMenu()
  if (process.platform !== 'darwin') tray.on('click', showMainWindow)
}

const REFRESH_BEFORE_MS = 30_000
let verificationTimer: ReturnType<typeof setTimeout> | null = null
let expiryTimer: ReturnType<typeof setTimeout> | null = null
let runtimeGeneration = 0
let stopRuntime: Promise<unknown> = Promise.resolve()
let desktopVerification: Promise<boolean> | null = null
let browserSignIn: AbortController | null = null
let signingOut = false
let bootEvaluated = false

function publishDesktopAccess(): void {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('account:desktop-access-changed', canUseRuntime())
  }
}

function clearAccountTimers(): void {
  if (verificationTimer) clearTimeout(verificationTimer)
  if (expiryTimer) clearTimeout(expiryTimer)
  verificationTimer = expiryTimer = null
}

function lockDesktop(): void {
  runtimeGeneration += 1
  clearAccountTimers()
  setRuntimeAccess(null)
  publishDesktopAccess()
  desktopActions.reset()
  activeWork.update({ chats: 0, approvals: 0, routines: 0, externalActions: 0 })
  desktopMenuState = { conversations: [], activeId: null }
  refreshTrayMenu()
  stopCollaborationReconciliation()
  stopCoreBroker()
  stopRuntime = Promise.allSettled([
    stopRuntime,
    stopCore(),
    stopPet(),
    clearCollaborationIdentity()
  ])
}

async function startDesktopRuntime(generation: number): Promise<void> {
  if (quitting || generation !== runtimeGeneration || !canUseRuntime()) return
  await spawnCore(isDev, preview?.root ?? null)
  if (quitting || generation !== runtimeGeneration || !canUseRuntime()) return
  if (petEnabled()) spawnPet(isDev)
  if (!preview && !bootEvaluated) {
    const bootRecord = readUpdateBootRecord(bootRecordPath)
    const requireProbation = bootRecord?.pendingVersion === app.getVersion()
    const coreHealthy = (await waitForCoreSettle(requireProbation, generation)) === 'running'
    if (generation !== runtimeGeneration || !canUseRuntime() || quitting) return
    bootEvaluated = true
    updates.evaluateBoot(coreHealthy)
  }
}

async function allowDesktop(account: VerifiedAccount): Promise<void> {
  // A refreshed session for another owner must never inherit a live core.
  if (expiryTimer && runtimeAccountId() !== account.id) lockDesktop()
  const generation = runtimeGeneration
  await stopRuntime
  if (quitting || signingOut || generation !== runtimeGeneration || account.expiresAt <= Date.now()) return
  const wasAllowed = canUseRuntime()
  clearAccountTimers()
  setRuntimeAccess(account)
  if (!canUseRuntime()) {
    lockDesktop()
    return
  }
  const remaining = account.expiresAt - Date.now()
  expiryTimer = setTimeout(lockDesktop, remaining)
  // When an early refresh fails, the old verified token can live to expiry.
  const refreshDelay = Math.max(5_000, remaining - REFRESH_BEFORE_MS)
  if (refreshDelay < remaining) {
    verificationTimer = setTimeout(() => void checkDesktopAccess(true), refreshDelay)
  }
  if (!wasAllowed) {
    publishDesktopAccess()
    void startDesktopRuntime(generation).catch(() => console.error('Collie runtime failed to start.'))
  }
}

function checkDesktopAccess(renew = false): Promise<boolean> {
  if (offlinePreview || signingOut || browserSignIn || quitting) return Promise.resolve(false)
  if (expiryTimer && !canUseRuntime()) lockDesktop()
  if (!renew && canUseRuntime()) return Promise.resolve(true)
  if (desktopVerification) return desktopVerification
  const generation = runtimeGeneration
  desktopVerification = verifyStoredAccount(renew ? REFRESH_BEFORE_MS : 0).then(async (account) => {
    if (generation !== runtimeGeneration || signingOut || browserSignIn || quitting) return false
    if (account) await allowDesktop(account)
    else if (canUseRuntime()) lockDesktop()
    return canUseRuntime()
  }).finally(() => { desktopVerification = null })
  return desktopVerification
}

const SIGNED_OUT_CHANNELS = new Set([
  'account:pending-invite',
  'account:stage-invite',
  'account:dismiss-invite',
  'account:desktop-access',
  'account:start-sign-in',
  'account:cancel-sign-in',
  'account:sign-out',
  'collie:core-state',
  'collie:desktop-ready',
  'collie:show-window',
  'collie:update-status',
  'collie:check-for-update',
  'collie:download-update',
  'collie:restart-and-install-update',
  'collie:dismiss-update-failure'
])

function registerIpc(): void {
  // Only the app's own top-level frame at the exact renderer URL may call IPC.
  const validSender = (event: Electron.IpcMainInvokeEvent): boolean => {
    return isTrustedIpcSender(
      event.senderFrame,
      mainWindow?.webContents.mainFrame ?? null,
      trustedRendererUrl
    )
  }
  const handle = <T extends unknown[]>(
    channel: string,
    handler: (...args: T) => unknown | Promise<unknown>
  ): void => {
    ipcMain.handle(channel, guardIpcHandler(validSender, (...args: T) => {
      if (preview && !previewChannelAllowed(channel, pilot)) {
        throw new Error('This action is unavailable in the isolated preview.')
      }
      if (!SIGNED_OUT_CHANNELS.has(channel)) requireRuntimeAccess()
      return handler(...args)
    }))
  }
  const textArg = (value: unknown, label: string, max = 500): string => {
    if (typeof value !== 'string' || !value.trim() || value.length > max) throw new Error(`Invalid ${label}.`)
    return value.trim()
  }

  handle('collie:desktop-ready', (ready: boolean) => {
    // The renderer unsubscribes after lockDesktop has reset the queue.
    if (canUseRuntime()) desktopActions.setReady(ready === true)
  })
  handle('collie:desktop-menu', (state: DesktopMenuState) => {
    if (!state || !Array.isArray(state.conversations)) return
    const next: DesktopMenuState = {
      activeId: typeof state.activeId === 'string' ? state.activeId : null,
      conversations: state.conversations.slice(0, 10).filter((item) =>
        item && typeof item.id === 'string' && typeof item.title === 'string'
      ).map(({ id, title }) => ({ id: id.slice(0, 500), title: title.slice(0, 200) }))
    }
    if (JSON.stringify(next) === JSON.stringify(desktopMenuState)) return
    desktopMenuState = next
    refreshTrayMenu()
  })
  handle('collie:engine-state', currentEngine)
  handle('collie:core-state', () => coreState())
  // #122: the renderer no longer holds the per-boot token or opens its own
  // socket to the core. Every command is relayed here, over main's single
  // authenticated connection (core-client.ts CoreBroker), guarded by the
  // exact renderer-URL sender check.
  handle('collie:core-send', (frame: CoreCommandFrame): Promise<unknown> => coreSend(frame))
  handle('collie:secure-storage-status', () => ({
    available: secureStorageAvailable(),
    platform: process.platform
  }))
  handle('collie:save-secret', (provider: string, key: string) =>
    saveSecret(provider, key)
  )
  handle('collie:stage-secret-change', (provider: string, key: string) =>
    stageSecretChange(provider, key)
  )
  handle('collie:finalize-secret-change', (transactionId: string) =>
    finalizeSecretChange(transactionId)
  )
  handle('collie:rollback-secret-change', (transactionId: string) =>
    rollbackSecretChange(transactionId)
  )
  handle('collie:delete-secret', (provider: string) => deleteSecret(provider))
  handle('collie:list-secrets', () => listSecretProviders())
  // Count only — the values themselves are pushed to the core by the main
  // process (core-client.ts); decrypted secrets never cross into the renderer.
  handle('collie:stored-secret-count', () => listSecretProviders().length)
  handle('collie:submit-connector-credentials', (submission: unknown) =>
    submitConnectorCredentials(submission)
  )
  handle('collie:preview-connector-import', (source: string | Record<string, unknown>) =>
    previewConnectorImport(source)
  )
  handle('collie:discard-connector-import-secrets', (handles: unknown) =>
    discardConnectorImportSecrets(handles)
  )
  handle('collie:preview-connector-import-file', async () => {
    if (!mainWindow) return null
    const result = await dialog.showOpenDialog(mainWindow, {
      title: 'Import a connection file',
      properties: ['openFile'],
      filters: [{ name: 'JSON files', extensions: ['json'] }]
    })
    if (result.canceled || result.filePaths.length !== 1) return null
    const path = result.filePaths[0]
    const stats = await statAsync(path)
    if (!stats.isFile() || stats.size > 1024 * 1024) {
      throw new Error('Choose a JSON connection file smaller than 1 MB.')
    }
    const preview = await previewConnectorImport(await readFileAsync(path, 'utf8'))
    return { file_name: basename(path), ...preview }
  })
  handle('account:desktop-access', () => checkDesktopAccess())
  handle('account:start-sign-in', async () => {
    if (expiryTimer && !canUseRuntime()) lockDesktop()
    if (canUseRuntime()) return getAccountState()
    if (browserSignIn || signingOut) throw new Error('A sign-in change is already in progress.')
    const controller = new AbortController()
    browserSignIn = controller
    try {
      const account = await startAccountSignIn({ signal: controller.signal })
      await allowDesktop(account)
      return { signedIn: canUseRuntime(), email: account.email, expiresAt: account.expiresAt, access: 'unknown' }
    } finally {
      browserSignIn = null
    }
  })
  handle('account:cancel-sign-in', () => browserSignIn?.abort())
  handle('collie:submit-feedback', (submission: unknown) => submitFeedback(submission))
  handle('account:get-state', () => getAccountState())
  handle('account:inference-status', () => managedStatus())
  handle('account:use-inference', async () => {
    const status = await managedStatus()
    if (!status.available) return { configured: false, error: status.message }
    return commandWithCore('activate_managed_provider', {})
  })
  handle('account:sign-out', async () => {
    if (signingOut) throw new Error('Sign-out is already in progress.')
    signingOut = true
    browserSignIn?.abort()
    lockDesktop()
    try {
      return await signOut()
    } finally {
      signingOut = false
    }
  })
  // Account cloud sync (account-cloud-sync.md): per-device snapshots,
  // opt-in. Payloads never include secrets; RLS scopes every REST call.
  handle('account:sync-status', () => getSyncStatus())
  handle('account:sync-enable', (enabled: boolean) => enableSync(Boolean(enabled)))
  handle('account:sync-upload', () => uploadSnapshot())
  handle('account:sync-list', () => listSnapshots())
  handle('account:sync-restore', (deviceId: string) => restoreFromDevice(String(deviceId)))
  handle('account:pending-invite', pendingInvite)
  handle('account:stage-invite', (url: unknown) => {
    if (!stageInvite(url)) throw new Error('Paste a Collie invitation link.')
    mainWindow?.webContents.send('account:invite-changed')
    return pendingInvite()
  })
  handle('account:dismiss-invite', (id: unknown) => {
    dismissInvite(id)
    mainWindow?.webContents.send('account:invite-changed')
  })
  handle('collaboration:copy-link', (id: unknown, revision: unknown, accepted: unknown) =>
    copyInvite(textArg(id, 'session'), revision, accepted))
  handle('collaboration:revoke-link', (id: unknown) => revokeInvite(textArg(id, 'session')))
  handle('collaboration:preview-link', previewInvite)
  handle('collaboration:join-link', joinInvite)
  handle('collaboration:bootstrap', () => bootstrapCollaboration())
  handle('collaboration:create-organization', (name: unknown) => collaborationBackend('create_organization', { name: textArg(name, 'organization name', 120) }))
  handle('collaboration:invite-organization', (organizationId: unknown, userId: unknown, displayName: unknown) => collaborationBackend('invite_organization', { org_id: textArg(organizationId, 'organization'), user_id: textArg(userId, 'account'), display_name: textArg(displayName, 'display name', 120), invite_id: randomUUID() }))
  handle('collaboration:accept-organization-invite', (inviteId: unknown) => collaborationBackend('accept_organization_invite', { invite_id: textArg(inviteId, 'invitation') }))
  handle('collaboration:directory', (organizationId: unknown, query: unknown) => collaborationBackend('directory', { org_id: textArg(organizationId, 'organization'), query: typeof query === 'string' ? query.slice(0, 200) : '' }))
  handle('collaboration:create-session', (organizationId: unknown, title: unknown) => collaborationBackend('create_session', { org_id: textArg(organizationId, 'organization'), title: textArg(title, 'title', 200) }))
  handle('collaboration:invite', (sessionId: unknown, memberId: unknown, policy: unknown) => {
    if (!policy || typeof policy !== 'object') throw new Error('Describe the invitation audience.')
    const value = policy as Record<string, unknown>
    if (typeof value.includes_existing_history !== 'boolean') throw new Error('The invitation audience is invalid.')
    return collaborationBackend('invite', { session_id: textArg(sessionId, 'session'), user_id: textArg(memberId, 'member'), invite_id: randomUUID(), audience_policy: { summary: textArg(value.summary, 'audience summary', 500), includes_existing_history: value.includes_existing_history }, audience_policy_version: 1 })
  })
  handle('collaboration:accept-invite', (inviteId: unknown, audienceConsent: unknown, policyVersion: unknown) => {
    if (typeof audienceConsent !== 'boolean' || !Number.isSafeInteger(policyVersion) || Number(policyVersion) < 1) throw new Error('Review the invitation audience before accepting.')
    return collaborationBackend('accept_invite', { invite_id: textArg(inviteId, 'invitation'), audience_consent: audienceConsent, audience_policy_version: Number(policyVersion) })
  })
  handle('collaboration:open-session', (sessionId: unknown) => openSharedSession(textArg(sessionId, 'session')))
  handle('collaboration:send-message', (sessionId: unknown, content: unknown, expectedRevision: unknown, mentionedUserIds: unknown) => sendSharedMessage(textArg(sessionId, 'session'), textArg(content, 'message', 2 * 1024 * 1024), typeof expectedRevision === 'number' ? expectedRevision : undefined, false, mentionedUserIds as string[] | undefined))
  handle('collaboration:edit-message', (sessionId: unknown, messageId: unknown, content: unknown, expectedRevision: unknown) => changeSharedMessage('edit_message', textArg(sessionId, 'session'), textArg(messageId, 'message'), textArg(content, 'message', 2 * 1024 * 1024), Number(expectedRevision)))
  handle('collaboration:delete-message', (sessionId: unknown, messageId: unknown, expectedRevision: unknown) => changeSharedMessage('delete_message', textArg(sessionId, 'session'), textArg(messageId, 'message'), '', Number(expectedRevision)))
  handle('collaboration:upload-file', (sessionId: unknown, expectedRevision: unknown, membershipRevision: unknown) => uploadSharedFile(mainWindow, textArg(sessionId, 'session'), Number(expectedRevision), Number(membershipRevision)))
  handle('collaboration:list-files', (sessionId: unknown) => listSharedFiles(textArg(sessionId, 'session')))
  handle('collaboration:download-file', (sessionId: unknown, fileId: unknown) => downloadSharedFile(mainWindow, textArg(sessionId, 'session'), textArg(fileId, 'file')))
  handle('collaboration:run-private', (sessionId: unknown, content: unknown) => runSharedPrivately(textArg(sessionId, 'session'), textArg(content, 'request', 2 * 1024 * 1024)))
  handle('collaboration:publish-draft', (draftId: unknown, content: unknown) => publishSharedDraft(textArg(draftId, 'draft'), textArg(content, 'publication', 2 * 1024 * 1024)))
  handle('collaboration:list-private-drafts', () => listPrivateDrafts())
  handle('collaboration:stop-session-run', (sessionId: unknown) => stopSessionRun(textArg(sessionId, 'session')))
  handle('collaboration:resolve-reconciliation', (runId: unknown) => collaborationBackend('resolve_reconciliation', { run_id: textArg(runId, 'request') }))
  handle('collaboration:request-archive', (sessionId: unknown) => collaborationBackend('request_archive', { session_id: textArg(sessionId, 'session') }))
  handle('collaboration:archive-status', (sessionId: unknown) => collaborationBackend('archive_status', { session_id: textArg(sessionId, 'session') }))
  handle('collaboration:save-archive', (sessionId: unknown) => saveVerifiedArchive(textArg(sessionId, 'session')))
  handle('collaboration:export-archive', (archivePath: unknown) => exportSharedArchive(mainWindow, textArg(archivePath, 'archive path', 4096)))
  handle('collaboration:import-archive', () => importSharedArchive(mainWindow))
  handle('collaboration:list-local-archives', () => listLocalArchives())
  handle('collaboration:continue-session', (sessionId: unknown, title: unknown) => collaborationBackend('continue_session', { session_id: textArg(sessionId, 'session'), ...(typeof title === 'string' && title.trim() ? { title: title.trim().slice(0, 200) } : {}) }))
  handle('collaboration:revoke-member', (sessionId: unknown, memberId: unknown) => collaborationBackend('revoke_member', { session_id: textArg(sessionId, 'session'), user_id: textArg(memberId, 'member') }))
  handle('collaboration:install-slack', (organizationId: unknown) => installSlack(textArg(organizationId, 'organization')))
  handle('collaboration:link-slack-sender', (installationId: unknown) => beginSlackSenderLink(textArg(installationId, 'Slack installation')))
  handle('collaboration:select-slack-channel', (organizationId: unknown, installationId: unknown, channelId: unknown) => selectSlackChannel(textArg(organizationId, 'organization'), textArg(installationId, 'Slack installation'), textArg(channelId, 'Slack channel')))
  handle('collaboration:notifications', (cursor: unknown) => collaborationBackend('notifications', { cursor: typeof cursor === 'number' && Number.isSafeInteger(cursor) && cursor >= 0 ? cursor : 0, limit: 100 }))
  handle('collaboration:ack-notifications', (through: unknown) => {
    if (typeof through !== 'number' || !Number.isSafeInteger(through) || through < 0) throw new Error('The notification cursor is invalid.')
    return collaborationBackend('ack_notifications', { through })
  })
  handle('collaboration:set-routine-delivery', (routineId: unknown, sessionId: unknown, audienceRevision: unknown) => setRoutineDelivery(textArg(routineId, 'routine'), sessionId === null ? null : textArg(sessionId, 'session'), typeof audienceRevision === 'number' ? audienceRevision : undefined))
  handle('collaboration:slack-settings', (organizationId: unknown) => collaborationBackend('slack_settings', { org_id: textArg(organizationId, 'organization') }))
  handle('collaboration:link-slack-channel', (organizationId: unknown, installationId: unknown, channelId: unknown) => collaborationBackend('select_slack_channel', { org_id: textArg(organizationId, 'organization'), installation_id: textArg(installationId, 'Slack installation'), channel_id: textArg(channelId, 'Slack channel') }))
  handle('collie:browser-file', (conversationId: string, command: import('../shared/browser').BrowserCommand, direction: 'upload' | 'download') => {
    if (direction !== 'upload' && direction !== 'download') throw new Error('Choose upload or download.')
    return browserFileAction(mainWindow, conversationId, command, direction)
  })
  handle('collie:pick-attachments', async (): Promise<SelectedAttachment[]> => {
    const options = {
      title: 'Attach files to your message',
      properties: ['openFile', 'multiSelections'] as Array<'openFile' | 'multiSelections'>,
      filters: [
        {
          name: 'Images and documents',
          extensions: [
            'png', 'jpg', 'jpeg', 'webp', 'gif', 'pdf', 'txt', 'md', 'csv', 'json',
            'html', 'xml', 'yaml', 'yml', 'docx', 'xlsx', 'pptx'
          ]
        }
      ]
    }
    const result = mainWindow
      ? await dialog.showOpenDialog(mainWindow, options)
      : await dialog.showOpenDialog(options)
    if (result.canceled) return []
    if (result.filePaths.length > 4) {
      throw new Error('Choose up to four files at a time.')
    }
    let total = 0
    const attachments: SelectedAttachment[] = []
    for (const path of result.filePaths) {
      const stats = await statAsync(path)
      if (stats.size > 6 * 1024 * 1024) throw new Error(`${basename(path)} is larger than 6 MB.`)
      total += stats.size
      if (total > 24 * 1024 * 1024) throw new Error('Keep the total attachment size under 24 MB.')
      const mime = ATTACHMENT_MIME[extname(path).toLowerCase()]
      if (!mime) throw new Error(`${basename(path)} is not a supported file type.`)
      const data = await readFileAsync(path)
      attachments.push({
        name: basename(path),
        mime,
        size: stats.size,
        data_url: `data:${mime};base64,${data.toString('base64')}`
      })
    }
    return attachments
  })
  handle('collie:pick-project-folder', async (): Promise<string | null> => {
    const options = {
      title: 'Choose a project folder',
      buttonLabel: 'Use this folder',
      properties: ['openDirectory', 'createDirectory'] as Array<'openDirectory' | 'createDirectory'>
    }
    const result = mainWindow
      ? await dialog.showOpenDialog(mainWindow, options)
      : await dialog.showOpenDialog(options)
    return result.canceled ? null : result.filePaths[0] || null
  })
  handle('collie:pick-file-access-folders', async (): Promise<string[]> => {
    const options = {
      title: 'Choose folders Collie can use',
      buttonLabel: 'Allow these folders',
      properties: ['openDirectory', 'multiSelections', 'createDirectory'] as Array<
        'openDirectory' | 'multiSelections' | 'createDirectory'
      >
    }
    const result = mainWindow
      ? await dialog.showOpenDialog(mainWindow, options)
      : await dialog.showOpenDialog(options)
    if (result.canceled) return []
    if (result.filePaths.length > 16) throw new Error('Choose up to 16 folders at a time.')

    const folders: string[] = []
    const seen = new Set<string>()
    for (const selectedPath of result.filePaths) {
      if (!isAbsolute(selectedPath) || selectedPath.startsWith('\\\\')) {
        throw new Error('Choose a folder stored on this computer.')
      }
      const canonicalPath = await realpathAsync(selectedPath)
      if (canonicalPath.startsWith('\\\\')) {
        throw new Error('Choose a folder stored on this computer.')
      }
      await assertLocalWindowsFileAccessFolder(canonicalPath)
      const stats = await statAsync(canonicalPath)
      if (!stats.isDirectory()) throw new Error(`${basename(selectedPath)} is not a folder.`)
      const key = canonicalPath.toLowerCase()
      if (!seen.has(key)) {
        seen.add(key)
        folders.push(canonicalPath)
      }
    }
    return folders
  })
  handle('collie:open-external', (url: string) => {
    if (!preview && isSafeExternalUrl(url)) shell.openExternal(url)
  })
  handle('collie:show-window', showMainWindow)
  handle('collie:pet-command', (command: string): boolean => {
    // The pet process polls ~/.collie/pet_command.json (F078)
    if (!isAllowedPetCommand(command)) return false
    // "show" also revives the pet if its process isn't running
    if (command === 'show' && !petRunning()) {
      spawnPet(isDev)
    }
    return sendPetCommand(command)
  })
  handle('collie:pet-status', () => ({
    enabled: petEnabled(),
    running: petRunning()
  }))
  handle('collie:set-pet-enabled', (enabled: boolean) => {
    if (typeof enabled !== 'boolean') return { enabled: petEnabled(), running: petRunning() }
    setPetEnabled(enabled)
    if (enabled) spawnPet(isDev)
    else void stopPet()
    return { enabled: petEnabled(), running: petRunning() }
  })
  handle('collie:update-status', () => updates.getStatus())
  handle('collie:check-for-update', () => updates.check())
  handle('collie:download-update', () => updates.download())
  handle('collie:restart-and-install-update', () => updates.restartAndInstall())
  handle('collie:dismiss-update-failure', () => updates.dismissUpdateFailure())
  handle('collie:update-active-work', (snapshot: ActiveWorkSnapshot) => {
    if (!isActiveWorkSnapshot(snapshot)) return false
    activeWork.update(clampActiveWork(snapshot))
    return true
  })
  handle('collie:thing-read', (conversationId: string, thingId: string) =>
    thingRead(conversationId, thingId))
  handle('collie:thing-open', (conversationId: string, thingId: string) =>
    thingOpen(conversationId, thingId))
  handle('collie:thing-show-in-folder', (conversationId: string, thingId: string) =>
    thingShowInFolder(conversationId, thingId))
  handle('collie:thing-save-copy', (conversationId: string, thingId: string) =>
    thingSaveCopy(conversationId, thingId))
}

function clampActiveWork(snapshot: ActiveWorkSnapshot): ActiveWorkSnapshot {
  // Bounded counters: absurd values (e.g. after a renderer desync) must not
  // push the update-blocker into a lie about active work.
  const cap = (n: number): number => (Number.isFinite(n) ? Math.min(1000, Math.max(0, n)) : 0)
  return {
    chats: cap(snapshot.chats),
    approvals: cap(snapshot.approvals),
    routines: cap(snapshot.routines),
    externalActions: cap(snapshot.externalActions)
  }
}

/**
 * Wait for the Python core to reach a settled state after spawnCore, so the
 * post-update boot verification can judge the new version honestly.
 *
 * The policy lives in update-boot-settle.ts (pure, unit-tested). When a
 * pending update record matches the running version we require the core to
 * stay `running` continuously for the probation window — a single ready
 * message is NOT sustained health, and accepting a core that crashes seconds
 * later would permanently clear the boot record and hide the notice. On a
 * normal first boot there is no probation and the first `running` sample
 * resolves immediately so startup is not delayed.
 */
async function waitForCoreSettle(requireProbation: boolean, generation: number): Promise<'running' | 'failed'> {
  const config = DEFAULT_CORE_SETTLE_CONFIG
  return new Promise((resolve) => {
    let machine = createCoreSettleMachine(Date.now(), requireProbation)
    const poll = (): void => {
      if (generation !== runtimeGeneration || quitting) {
        resolve('failed')
        return
      }
      machine = sampleCoreSettle(
        machine,
        coreState().state as CoreSettleState,
        Date.now(),
        config
      )
      if (machine.verdict !== null) {
        resolve(machine.verdict)
        return
      }
      setTimeout(poll, config.pollIntervalMs)
    }
    poll()
  })
}

function isActiveWorkSnapshot(value: unknown): value is ActiveWorkSnapshot {
  if (!value || typeof value !== 'object') return false
  const snapshot = value as Record<string, unknown>
  return ['chats', 'approvals', 'routines', 'externalActions'].every(
    (key) =>
      typeof snapshot[key] === 'number' &&
      Number.isFinite(snapshot[key]) &&
      (snapshot[key] as number) >= 0
  )
}

async function readProductMetrics(): Promise<unknown> {
  if (!canUseRuntime() || coreState().state !== 'running') return null
  return commandWithCore('get_product_metrics', {})
}

app.whenReady().then(async () => {
  // A rejected launch must never create a window, tray, or supervised core.
  if (!gotLock) return
  // Count launched installs even if onboarding or core startup fails.
  if (!preview) startHeartbeat(readProductMetrics)
  // Windows toasts (OS notifications) require an App User Model ID before
  // any notification is created, or they are silently dropped.
  if (process.platform === 'win32') {
    app.setAppUserModelId(preview ? 'com.collie.app.preview' : 'com.collie.app')
  }
  if (preview) {
    session.defaultSession.webRequest.onBeforeRequest((details, callback) => {
      callback({ cancel: !previewRequestAllowed(details.url) })
    })
  }
  if (!offlinePreview) await startKeychainServer(!preview)
  if (quitting) return
  registerIpc()
  createWindow()
  app.on('activate', showMainWindow)
  // #122: forward every core-pushed event (ready/delta/message/card/
  // approval_*, connection_opened, ...) to the app's own renderer. The
  // renderer no longer opens a socket to the core, so this is the only
  // path by which it learns about core activity.
  onCoreEvent((event) => {
    if (canUseRuntime() && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('collie:core-event', event)
    }
  })
  createTray()
  updates.onStatus((status) => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('collie:update-status-changed', status)
    }
  })
  onCoreReady(() => {
    if (!canUseRuntime()) return
    connectCoreBroker()
    if (!preview) flushMetrics(readProductMetrics)
    void pushStoredSecretsToCore()
    if (!preview) startCollaborationReconciliation()
  })
  powerMonitor.on('resume', () => {
    // The host clock can advance past expiry while Electron is suspended.
    if (expiryTimer && !canUseRuntime()) lockDesktop()
  })
  void checkDesktopAccess()
  // Check for updates even while desktop sign-in is pending.
  // A pending failed-update notice keeps the stage: the user drives the next check.
  if (!preview) {
    updateCheckTimer = setTimeout(() => {
      updateCheckTimer = null
      if (!updates.getStatus().failedUpdate) {
        void updates.check()
      }
    }, 15_000)
  }

})

app.on('before-quit', () => {
  quitting = true
  browserSignIn?.abort()
  clearAccountTimers()
  setRuntimeAccess(null)
  tray?.destroy()
  tray = null
  // A pending reload must not fire after the app has started quitting.
  rendererRecoverySupervisor.cancelPendingReload()
  if (updateCheckTimer) {
    clearTimeout(updateCheckTimer)
    updateCheckTimer = null
  }
})

let childrenStopped = false

app.on('will-quit', (event) => {
  // Quit is held open while the core and the pet are torn down. Both escalate
  // from a polite signal to a forced tree kill, which cannot be done
  // synchronously, so the quit is re-issued once cleanup settles.
  if (!gotLock || childrenStopped) return
  event.preventDefault()
  stopCollaborationReconciliation()
  stopHeartbeat()
  stopCoreBroker()
  stopKeychainServer()
  void Promise.allSettled([stopRuntime, stopCore(), stopPet()]).then(() => {
    childrenStopped = true
    // With no running children, this microtask can run before Electron has
    // finished cancelling will-quit. A reentrant quit is ignored on Windows.
    setImmediate(() => {
      clearShutdownBackstop()
      app.quit()
    })
  })
})

app.on('window-all-closed', () => {
  if (shouldQuitWithoutWindows(process.platform, tray !== null)) app.quit()
})
