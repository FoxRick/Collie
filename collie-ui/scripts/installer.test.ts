import { existsSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const { load } = createRequire(import.meta.url)('js-yaml')
const config = load(readFileSync('electron-builder.yml', 'utf8'))

describe('Windows setup', () => {
  it('uses the stock per-user installer and launches after interactive setup', () => {
    expect(config.win.target).toContainEqual({ target: 'nsis', arch: ['x64'] })
    expect(config.nsis).toMatchObject({ oneClick: true, perMachine: false, runAfterFinish: true })
    expect(config.nsis.allowToChangeInstallationDirectory).toBeFalsy()
    expect(config.nsis.include).toBeUndefined()
    // electron-builder discovers this file even without an explicit include.
    expect(existsSync(join(config.directories.buildResources, 'installer.nsh'))).toBe(false)
  })

  it('keeps the existing install identity, profile and shortcut choices on upgrade', () => {
    expect(config.appId).toBe('com.collie.app')
    expect(config.nsis.guid).toBeUndefined()
    expect(config.nsis.deleteAppDataOnUninstall).toBeFalsy()
    expect(config.nsis.createDesktopShortcut).not.toBe('always')
  })

  it('keeps Chromium resources for the supported languages and regional variants', () => {
    expect(config.win.electronLanguages).toEqual(
      expect.arrayContaining(['en-US', 'en-GB', 'de', 'es', 'es-419', 'fr', 'ja'])
    )
  })

  it('excludes source maps from packaged app files', () => {
    expect(config.files).toContain('!**/*.map')
  })
})
