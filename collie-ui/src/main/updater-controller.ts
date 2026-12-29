import type { EventEmitter } from 'events'
import { FAILED_UPDATE_COPY } from '../shared/recovery'
import {
  emptyUpdateBootRecord,
  evaluateUpdateBootRecord,
  readUpdateBootRecord,
  recordPendingUpdate,
  writeUpdateBootRecord
} from './update-boot-record'

export type UpdatePhase =
  | 'idle'
  | 'checking'
  | 'available'
  | 'downloading'
  | 'ready'
  | 'current'
  | 'failed'
  | 'rollback'

/** The just-installed version whose core failed to boot healthy. */
export interface FailedUpdateInfo {
  pendingVersion: string | null
  previousVersion: string | null
}

export interface UpdateStatus {
  preview?: boolean
  phase: UpdatePhase
  currentVersion: string
  availableVersion?: string
  percent?: number
  message?: string
  /**
   * Non-null while a failed update needs the user's attention. Survives
   * every phase transition (checks, downloads, errors) and is only cleared
   * by an accepted boot or an explicit dismiss.
   */
  failedUpdate: FailedUpdateInfo | null
}

export interface ActiveWorkSnapshot {
  chats: number
  approvals: number
  routines: number
  externalActions: number
}

export interface InstallResult {
  installed: boolean
  blockedBy: string[]
}

interface UpdateInfo {
  version: string
}

interface ProgressInfo {
  percent: number
}

export interface AutoUpdaterLike extends EventEmitter {
  autoDownload: boolean
  autoInstallOnAppQuit: boolean
  allowPrerelease: boolean
  channel: string | null
  allowDowngrade: boolean
  checkForUpdates(): Promise<unknown>
  downloadUpdate(): Promise<unknown>
  quitAndInstall(isSilent?: boolean, isForceRunAfter?: boolean): void
}

export class ActiveWorkTracker {
  private snapshot: ActiveWorkSnapshot | null = null

  update(snapshot: ActiveWorkSnapshot): void {
    this.snapshot = {
      chats: Math.max(0, Math.floor(snapshot.chats)),
      approvals: Math.max(0, Math.floor(snapshot.approvals)),
      routines: Math.max(0, Math.floor(snapshot.routines)),
      externalActions: Math.max(0, Math.floor(snapshot.externalActions))
    }
  }

  blockers(): string[] {
    if (!this.snapshot) return ['activity status unavailable']
    const blockers: string[] = []
    if (this.snapshot.chats) blockers.push('active chat')
    if (this.snapshot.approvals) blockers.push('pending approval')
    if (this.snapshot.routines) blockers.push('running routine')
    if (this.snapshot.externalActions) blockers.push('active external action')
    return blockers
  }
}

export class UpdateController {
  private status: Omit<UpdateStatus, 'failedUpdate'>
  private failedUpdate: FailedUpdateInfo | null = null
  private readonly listeners = new Set<(status: UpdateStatus) => void>()

  constructor(
    private readonly updater: AutoUpdaterLike | null,
    currentVersion: string,
    private readonly enabled: boolean,
    private readonly activeWork: ActiveWorkTracker,
    private readonly beforeInstall: () => void = () => undefined,
    private readonly bootRecordPath: string | null = null
  ) {
    this.status = { phase: 'idle', currentVersion }
    if (!updater) {
      this.status.preview = true
      return
    }
    updater.autoDownload = false
    updater.autoInstallOnAppQuit = false
    updater.allowPrerelease = true
    updater.channel = 'alpha'
    // electron-updater enables downgrades in the channel setter. Older builds
    // cannot honor the migration journal once the new core has written data.
    updater.allowDowngrade = false

    // Windows updates: when the published NSIS build was produced with a
    // code-signing certificate (see collie-ui/electron-builder.yml
    // win.publisherName + win.verifyUpdateCodeSignature), electron-updater
    // verifies the downloaded update's Authenticode signature against the
    // publisher before applying it, and rejects a mismatch. When the build
    // ships unsigned (no cert on the CI runner, as in current alpha) that
    // publisherName is absent from the installed update config, so signature
    // verification is skipped and updates proceed via the HTTPS feed + SHA256
    // hashes. No behavior change in this controller either way.

    updater.on('checking-for-update', () => this.setStatus({ phase: 'checking' }))
    updater.on('update-available', (info: UpdateInfo) =>
      this.setStatus({ phase: 'available', availableVersion: info.version })
    )
    updater.on('update-not-available', (info: UpdateInfo) =>
      this.setStatus({
        phase: 'current',
        availableVersion: info.version,
        message: 'Collie is up to date.'
      })
    )
    updater.on('download-progress', (progress: ProgressInfo) =>
      this.setStatus({ phase: 'downloading', percent: Math.max(0, Math.min(100, progress.percent)) })
    )
    updater.on('update-downloaded', (info: UpdateInfo) =>
      this.setStatus({ phase: 'ready', availableVersion: info.version, percent: 100 })
    )
    updater.on('error', (error: Error) =>
      this.setStatus({ phase: 'failed', message: safeError(error) })
    )
  }

  getStatus(): UpdateStatus {
    return { ...this.status, failedUpdate: this.failedUpdate }
  }

  onStatus(listener: (status: UpdateStatus) => void): () => void {
    this.listeners.add(listener)
    listener(this.getStatus())
    return () => this.listeners.delete(listener)
  }

  async check(): Promise<UpdateStatus> {
    if (!this.updater) return this.getStatus()
    if (!this.enabled) {
      this.setStatus({
        phase: 'current',
        message: 'Update checks are available in the installed app.'
      })
      return this.getStatus()
    }
    this.setStatus({ phase: 'checking' })
    try {
      await this.updater.checkForUpdates()
    } catch (error) {
      this.setStatus({ phase: 'failed', message: safeError(error) })
    }
    return this.getStatus()
  }

  async download(): Promise<UpdateStatus> {
    if (!this.updater || !this.enabled || this.status.phase !== 'available') return this.getStatus()
    this.setStatus({ phase: 'downloading', percent: 0 })
    try {
      await this.updater.downloadUpdate()
    } catch (error) {
      this.setStatus({ phase: 'failed', message: safeError(error) })
    }
    return this.getStatus()
  }

  restartAndInstall(): InstallResult {
    if (!this.updater || !this.enabled || this.status.phase !== 'ready') return { installed: false, blockedBy: ['update not ready'] }
    const blockedBy = this.activeWork.blockers()
    if (blockedBy.length) return { installed: false, blockedBy }
    this.recordPendingInstall()
    this.beforeInstall()
    this.updater.quitAndInstall(false, true)
    return { installed: true, blockedBy: [] }
  }

  /**
   * Persist the pending install before the app quits, so the next boot can
   * verify the new version actually came up healthy (see evaluateBoot).
   */
  private recordPendingInstall(): void {
    if (!this.bootRecordPath) return
    const pendingVersion = this.status.availableVersion
    if (!pendingVersion) return
    const current = readUpdateBootRecord(this.bootRecordPath) ?? emptyUpdateBootRecord()
    writeUpdateBootRecord(
      this.bootRecordPath,
      recordPendingUpdate(current, this.status.currentVersion, pendingVersion)
    )
  }

  /**
   * Called once at startup after the Python core settles. Accepts a pending
   * update whose version booted healthy; surfaces a failed-update notice
   * (detection + a recovery prompt — nothing is reinstalled automatically)
   * when the just-installed version could not start its core.
   */
  evaluateBoot(coreHealthy: boolean): UpdateStatus {
    if (!this.updater || !this.bootRecordPath) return this.getStatus()
    const record = readUpdateBootRecord(this.bootRecordPath)
    if (!record) return this.getStatus()
    const { evaluation, next } = evaluateUpdateBootRecord(
      record,
      this.status.currentVersion,
      coreHealthy
    )
    if (evaluation.kind === 'accepted') {
      writeUpdateBootRecord(this.bootRecordPath, next)
      this.failedUpdate = null
      this.setStatus({
        phase: 'current',
        message: `Collie ${this.status.currentVersion} is up to date.`
      })
    } else if (evaluation.kind === 'rollback-needed') {
      // Keep the record so the notice survives until the next accepted boot
      // or an explicit dismiss. Phase transitions never clear it.
      this.failedUpdate = {
        pendingVersion: record.pendingVersion,
        previousVersion: record.previousVersion
      }
      this.setStatus({
        phase: 'rollback',
        message: FAILED_UPDATE_COPY
      })
    }
    return this.getStatus()
  }

  /**
   * The user acknowledged the failed update: clear the boot record's
   * pending/previous versions (last-known-good stays untouched) and drop the
   * failure state. The current version is kept as-is — nothing is restored.
   */
  dismissUpdateFailure(): UpdateStatus {
    if (!this.failedUpdate) return this.getStatus()
    if (this.bootRecordPath) {
      const current = readUpdateBootRecord(this.bootRecordPath) ?? emptyUpdateBootRecord()
      writeUpdateBootRecord(this.bootRecordPath, {
        ...current,
        pendingVersion: null,
        previousVersion: null,
        updatedAt: new Date().toISOString()
      })
    }
    this.failedUpdate = null
    this.setStatus({
      phase: 'current',
      message: 'Update notice dismissed.'
    })
    return this.getStatus()
  }

  private setStatus(next: Omit<UpdateStatus, 'currentVersion' | 'failedUpdate'>): void {
    this.status = {
      currentVersion: this.status.currentVersion,
      availableVersion: next.availableVersion ?? this.status.availableVersion,
      ...next
    }
    const status = this.getStatus()
    for (const listener of this.listeners) listener(status)
  }
}

function safeError(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error)
  return (
    message
      .replace(/https?:\/\/\S+/gi, '[update server]')
      .replace(/[A-Za-z]:\\[^\s]+/g, '[local path]')
      .replace(/\b(token|key|secret|password)=\S+/gi, '$1=[redacted]')
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 240) || 'Update failed.'
  )
}
