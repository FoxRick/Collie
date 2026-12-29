import { existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'fs'
import { tmpdir } from 'os'
import { join, parse } from 'path'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { configurePreview, preparePreview, previewChannelAllowed, previewRequestAllowed } from './preview-profile'

let root: string
let defaults: { userData: string; home: string }

beforeEach(() => {
  root = realpathSync.native(mkdtempSync(join(tmpdir(), 'collie-preview-test-')))
  defaults = { userData: join(root, 'installed'), home: join(root, 'original') }
})
afterEach(() => rmSync(root, { recursive: true, force: true }))

it('keeps explicit preview profiles isolated even after default isolation is retired', () => {
  expect(preparePreview({}, defaults)).toBeNull()
  const dir = join(root, 'preview')
  const profile = preparePreview({ COLLIE_PREVIEW_ROOT: dir }, defaults)
  expect(profile).toEqual({ root: dir, userData: join(dir, 'electron'), home: join(dir, 'core') })
  expect(existsSync(profile!.userData)).toBe(true)
  expect(existsSync(profile!.home)).toBe(true)
  expect(existsSync(defaults.home)).toBe(false)
  expect(existsSync(defaults.userData)).toBe(false)
})

it('reopens the same isolated stores before sign-in without claiming a profile', () => {
  const env = { COLLIE_PREVIEW_ROOT: join(root, 'preview') }
  const first = preparePreview(env, defaults)!
  for (const path of [first.userData, first.home]) writeFileSync(join(path, 'fixture'), 'synthetic')
  const again = preparePreview({ ...env }, defaults)!
  expect(again).toEqual(first)
  for (const path of [again.userData, again.home]) {
    expect(readFileSync(join(path, 'fixture'), 'utf8')).toBe('synthetic')
  }
  expect(existsSync(join(again.home, '.engine-profile'))).toBe(false)
  expect(existsSync(defaults.userData)).toBe(false)
  expect(existsSync(defaults.home)).toBe(false)
})

it('honors existing paired overrides without sharing the installed home', () => {
  const pair = join(root, 'pair')
  const userData = join(pair, 'electron')
  const home = join(pair, 'core')
  const env: NodeJS.ProcessEnv = { COLLIE_ELECTRON_USER_DATA: userData, COLLIE_HOME: home }
  expect(configurePreview(fakeApp(false), env, defaults.home)).toEqual({ root: pair, userData, home, authenticatedPilot: false })
  expect(env.COLLIE_PREVIEW_ROOT).toBe(pair)
})

it('rejects empty, relative and overlapping profiles before creating either directory', () => {
  for (const dir of ['', 'relative', parse(root).root, join(root, '.Collie', 'next'), defaults.userData, defaults.home]) {
    expect(() => preparePreview({ COLLIE_PREVIEW_ROOT: dir }, defaults)).toThrow()
  }
  expect(() => preparePreview({
    COLLIE_ELECTRON_USER_DATA: join(root, 'ui'), COLLIE_HOME: defaults.home
  }, defaults)).toThrow()
  expect(existsSync(join(root, 'ui'))).toBe(false)
})

function fakeApp(isPackaged: boolean) {
  const paths: Record<string, string> = {
    appData: root,
    userData: join(root, isPackaged ? 'Collie' : 'Electron'),
    sessionData: defaults.userData
  }
  return {
    isPackaged,
    getPath: (name: string) => paths[name],
    setPath: (name: string, value: string) => { paths[name] = value }
  }
}

it('separates development, packaged and installed profiles before the instance lock', () => {
  const stores = new Set<string>()
  for (const packaged of [false, true]) {
    const app = fakeApp(packaged)
    const original = app.getPath('userData')
    const env: NodeJS.ProcessEnv = {}
    const preview = configurePreview(app, env, defaults.home)!
    expect(preview.authenticatedPilot).toBe(false)
    expect(app.getPath('userData')).toBe(preview.userData)
    expect(app.getPath('sessionData')).toBe(preview.userData)
    expect(env.COLLIE_PREVIEW_ROOT).toBe(preview.root)
    expect(env.COLLIE_HOME).toBe(join(preview.root, 'core'))
    expect(env.COLLIE_ELECTRON_USER_DATA).toBe(join(preview.root, 'electron'))
    expect(env.COLLIE_ELECTRON_USER_DATA).toBe(preview.userData)
    expect(existsSync(original)).toBe(false)
    stores.add(preview.home)
    stores.add(preview.userData)
    writeFileSync(join(preview.userData, 'fixture'), 'synthetic')
    const restarted = configurePreview(fakeApp(packaged), {}, defaults.home)!
    expect(restarted).toEqual(preview)
    expect(readFileSync(join(restarted.userData, 'fixture'), 'utf8')).toBe('synthetic')
  }
  expect(stores.size).toBe(4)
  expect(existsSync(defaults.home)).toBe(false)
})

it('rejects partial, arbitrary or conflicting overrides before creating preview paths', () => {
  const dir = join(root, 'override')
  for (const env of [
    { COLLIE_HOME: defaults.home },
    { COLLIE_ELECTRON_USER_DATA: join(dir, 'electron') },
    { COLLIE_HOME: join(dir, 'other'), COLLIE_ELECTRON_USER_DATA: join(dir, 'electron') },
    { COLLIE_HOME: join(dir, 'core'), COLLIE_ELECTRON_USER_DATA: join(dir, 'other') },
    { COLLIE_PREVIEW_ROOT: dir, COLLIE_HOME: defaults.home },
    { COLLIE_PREVIEW_ROOT: dir, COLLIE_ELECTRON_USER_DATA: defaults.userData }
  ]) {
    expect(() => configurePreview(fakeApp(true), env, defaults.home)).toThrow()
    expect(existsSync(dir)).toBe(false)
  }
})

it('rejects attempts to select the installed packaged profile from development', () => {
  expect(() => configurePreview(fakeApp(false), {
    COLLIE_ELECTRON_USER_DATA: join(root, 'Collie')
  }, defaults.home)).toThrow()
  expect(() => configurePreview(fakeApp(true), {
    COLLIE_PREVIEW_ROOT: defaults.home
  }, defaults.home)).toThrow()
})

it('allows local status and development assets without enabling production services', () => {
  for (const channel of ['account:start-sign-in', 'account:sign-out', 'account:sync-upload',
    'collaboration:install-slack', 'collie:open-external', 'collie:submit-feedback',
    'collie:core-send', 'collie:check-for-update', 'collie:download-update',
    'collie:restart-and-install-update', 'collie:dismiss-update-failure']) {
    expect(previewChannelAllowed(channel)).toBe(false)
  }
  expect(previewChannelAllowed('account:desktop-access')).toBe(true)
  expect(previewChannelAllowed('collie:update-status')).toBe(true)
  expect(previewRequestAllowed('file:///preview/index.html')).toBe(true)
  expect(previewRequestAllowed('http://127.0.0.1:5173/')).toBe(true)
  expect(previewRequestAllowed('ws://localhost:5173/')).toBe(true)
  expect(previewRequestAllowed('https://heycollie.com/account/desktop')).toBe(false)
  expect(previewRequestAllowed('https://localhost.example.com')).toBe(false)
})

it('requires explicit pilot selection, a fresh root and a development or unpacked host', () => {
  const pilot = { COLLIE_AUTHENTICATED_PILOT: '1' }
  const dir = join(root, 'pilot')
  const env = { ...pilot, COLLIE_PREVIEW_ROOT: dir }
  for (const value of [undefined, 'relative', root]) {
    expect(() => configurePreview(fakeApp(false), { ...pilot, COLLIE_PREVIEW_ROOT: value }, defaults.home)).toThrow()
  }
  const installed = fakeApp(true)
  installed.setPath('exe', join(root, 'Programs', 'Collie', 'Collie.exe'))
  expect(() => configurePreview(installed, env, defaults.home)).toThrow()
  expect(existsSync(dir)).toBe(false)
  const unpacked = fakeApp(true)
  unpacked.setPath('exe', join(root, 'dist', 'win-unpacked', 'Collie.exe'))
  expect(configurePreview(unpacked, env, defaults.home)?.authenticatedPilot).toBe(true)
  expect(unpacked.getPath('userData')).toBe(join(dir, 'electron'))
  expect(() => configurePreview(fakeApp(false), env, defaults.home)).toThrow()
  expect(configurePreview(fakeApp(false), {
    ...pilot, COLLIE_PREVIEW_ROOT: join(root, 'dev-pilot')
  }, defaults.home)?.authenticatedPilot).toBe(true)
  expect(configurePreview(fakeApp(false), {
    COLLIE_AUTHENTICATED_PILOT: 'true', COLLIE_PREVIEW_ROOT: join(root, 'offline')
  }, defaults.home)?.authenticatedPilot).toBe(false)
})

it('allows pilot authentication and local IPC while excluding production side effects', () => {
  for (const name of ['account:start-sign-in', 'account:sign-out', 'account:cancel-sign-in',
    'account:get-state', 'collie:core-send', 'collie:engine-state', 'collie:save-secret']) {
    expect(previewChannelAllowed(name, true)).toBe(true)
  }
  for (const name of ['account:sync-upload', 'account:sync-restore', 'collaboration:bootstrap',
    'collie:submit-feedback', 'collie:open-external', 'collie:check-for-update',
    'collie:download-update', 'collie:restart-and-install-update', 'account:use-inference']) {
    expect(previewChannelAllowed(name, true)).toBe(false)
  }
})
