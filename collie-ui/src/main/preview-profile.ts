import { existsSync, mkdirSync, realpathSync } from 'fs'
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'path'

// Production keeps Electron's installed userData and the original Collie home.
// Source builds always use an isolated profile. Packaged QA can opt in with
// COLLIE_PREVIEW_ROOT or the matching pair of preview directory overrides.

interface PreviewProfile {
  root: string
  userData: string
  home: string
}

// Resolve existing ancestors as well, so a junction into the installed
// profile cannot turn a new preview directory into a shared database.
function canonical(path: string): string {
  if (!isAbsolute(path) || (sep === '\\' && !/^[a-z]:[\\/]/i.test(path))) {
    throw new Error('Preview directories must use absolute local paths.')
  }
  let parent = resolve(path)
  const tail: string[] = []
  while (!existsSync(parent)) {
    if (dirname(parent) === parent) throw new Error('Preview directory is unavailable.')
    tail.unshift(basename(parent))
    parent = dirname(parent)
  }
  return join(realpathSync.native(parent), ...tail)
}

function contains(parent: string, child: string): boolean {
  const part = relative(parent, child)
  return !isAbsolute(part) && part !== '..' && !part.startsWith('..' + sep)
}

// Mirror the desktop contract in collie_core.engine.profile.lock_profile.
// A legacy pair is accepted only if both paths share the required layout.
function previewPaths(env: NodeJS.ProcessEnv): PreviewProfile {
  const electron = env.COLLIE_ELECTRON_USER_DATA?.trim()
  const core = env.COLLIE_HOME?.trim()
  const raw = env.COLLIE_PREVIEW_ROOT?.trim() ??
    (electron && core ? dirname(electron) : '')
  const root = canonical(raw)
  if (!basename(root) || root.split(sep).some(part => part.toLowerCase() === '.collie')) {
    throw new Error('Choose a dedicated preview directory outside .collie.')
  }
  const userData = join(root, 'electron')
  const home = join(root, 'core')
  for (const [supplied, expected] of [[electron, userData], [core, home]] as const) {
    if (relative(expected, canonical(expected)) ||
        (supplied !== undefined && relative(expected, canonical(supplied)))) {
      throw new Error('Preview directories must be electron and core under the same preview root.')
    }
  }
  return { root, userData, home }
}

// Recheck the exact environment at every spawn, including crash recovery.
export function isPreviewEnvironment(env: NodeJS.ProcessEnv, expectedRoot: string | null): boolean {
  if (expectedRoot === null) {
    if (env.COLLIE_PREVIEW_ROOT !== undefined || env.COLLIE_ELECTRON_USER_DATA !== undefined ||
        env.COLLIE_AUTHENTICATED_PILOT === '1') {
      throw new Error('Unexpected preview settings for the installed profile.')
    }
    return false
  }
  const { root, home, userData } = previewPaths(env)
  if (root !== expectedRoot || env.COLLIE_PREVIEW_ROOT !== root || env.COLLIE_HOME !== home ||
      env.COLLIE_ELECTRON_USER_DATA !== userData) {
    throw new Error('The isolated preview profile is incomplete or has changed.')
  }
  return true
}

export function preparePreview(
  env: NodeJS.ProcessEnv,
  defaults: Omit<PreviewProfile, 'root'>,
  otherInstalledPaths: string[] = []
): PreviewProfile | null {
  if (env.COLLIE_PREVIEW_ROOT === undefined && env.COLLIE_ELECTRON_USER_DATA === undefined) return null
  const { root, userData, home } = previewPaths(env)
  const installed = [defaults.userData, defaults.home, ...otherInstalledPaths].map(canonical)
  if (contains(userData, home) || contains(home, userData) ||
      installed.some(path => [userData, home].some(dir => contains(path, dir) || contains(dir, path)))) {
    throw new Error('Preview data must be separate from each other and the installed profile.')
  }
  if (env.COLLIE_AUTHENTICATED_PILOT === '1') {
    // A pilot never adopts data, cookies or credentials from an existing
    // directory. Reserve the root atomically before either store is created.
    if (existsSync(root)) throw new Error('Choose a new, unused folder for this authenticated pilot.')
    mkdirSync(dirname(root), { recursive: true, mode: 0o700 })
    mkdirSync(root, { mode: 0o700 })
  }
  for (const path of [userData, home]) mkdirSync(path, { recursive: true, mode: 0o700 })
  return { root, userData, home }
}

// Only the known electron-builder output layout qualifies as an unpacked
// package. Do not trust an environment flag claiming this is a dev build.
function unpackedExecutable(path: string): boolean {
  const exe = canonical(path).split(sep).join('/')
  return /\/dist\/(?:win-unpacked\/Collie\.exe|linux-unpacked\/collie|mac(?:-arm64|-x64|-universal)?\/Collie\.app\/Contents\/MacOS\/Collie)$/i.test(exe)
}

// Run before Electron's single-instance lock, session or account lookup.
// Always derive the same default for a given build, even when signed out.
export function configurePreview(
  app: Pick<Electron.App, 'isPackaged' | 'getPath' | 'setPath'>,
  env: NodeJS.ProcessEnv,
  originalHome: string
): (PreviewProfile & { authenticatedPilot: boolean }) | null {
  const authenticatedPilot = env.COLLIE_AUTHENTICATED_PILOT === '1'
  if (authenticatedPilot) {
    if (!isAbsolute(env.COLLIE_PREVIEW_ROOT?.trim() || '') ||
        (app.isPackaged && !unpackedExecutable(app.getPath('exe')))) {
      throw new Error('A pilot requires development or unpacked output and a new absolute COLLIE_PREVIEW_ROOT.')
    }
  }
  const explicit = env.COLLIE_PREVIEW_ROOT !== undefined || env.COLLIE_ELECTRON_USER_DATA !== undefined
  if (app.isPackaged && !explicit) return null

  const appData = app.getPath('appData')
  const defaults = { userData: app.getPath('userData'), home: originalHome }
  const options = explicit ? env : {
    ...env, COLLIE_PREVIEW_ROOT: join(appData, 'Collie Next Preview', 'development')
  }
  const preview = preparePreview(options, defaults, [join(appData, 'Collie'), join(appData, 'collie')])
  if (preview) {
    app.setPath('userData', preview.userData)
    app.setPath('sessionData', preview.userData)
    // Re-export canonical names so Windows child environments cannot retain
    // a differently cased alias of any inherited override.
    for (const key of Object.keys(env)) {
      if (/^COLLIE_(PREVIEW_ROOT|ELECTRON_USER_DATA|HOME)$/i.test(key)) delete env[key]
    }
    env.COLLIE_PREVIEW_ROOT = preview.root
    env.COLLIE_ELECTRON_USER_DATA = preview.userData
    env.COLLIE_HOME = preview.home
  }
  return preview ? { ...preview, authenticatedPilot } : null
}

// Pilots still pass the usual sender and runtime checks. Allow local desktop
// operations and normal authentication, without cloud sync or publication.
export function previewChannelAllowed(channel: string, authenticatedPilot = false): boolean {
  if (authenticatedPilot) {
    if (channel.startsWith('collie:')) {
      return !['collie:open-external', 'collie:submit-feedback', 'collie:check-for-update',
        'collie:download-update', 'collie:restart-and-install-update', 'collie:dismiss-update-failure'].includes(channel)
    }
    return ['account:desktop-access', 'account:start-sign-in', 'account:cancel-sign-in',
      'account:sign-out', 'account:get-state'].includes(channel)
  }
  return ['account:desktop-access', 'collie:core-state', 'collie:desktop-ready',
    'collie:show-window', 'collie:update-status'].includes(channel)
}

export function previewRequestAllowed(raw: string): boolean {
  try {
    const url = new URL(raw)
    if (['file:', 'data:', 'blob:', 'devtools:'].includes(url.protocol)) return true
    return ['http:', 'https:', 'ws:', 'wss:'].includes(url.protocol) &&
      ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  } catch {
    return false
  }
}
