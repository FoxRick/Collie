import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

const require = createRequire(import.meta.url)
const { verifyTag, verifyFeed } = require('./release-check.cjs')
const { preserveRuntimeExecutables } = require('./electron-builder-before-pack.cjs')
const version = '0.8.0-alpha.1'

describe('tagged desktop releases', () => {
  let root: string
  beforeEach(() => { root = mkdtempSync(join(tmpdir(), 'collie-release-')) })
  afterEach(() => { rmSync(root, { recursive: true, force: true }) })

  it('binds the alpha tag to both lock versions', () => {
    const lock = { version, packages: { '': { version } } }
    expect(() => verifyTag('v' + version, version, lock)).not.toThrow()
    expect(() => verifyTag('v0.8.0-alpha.2', version, lock)).toThrow(/agree/)
    expect(() => verifyTag('v' + version, version, { ...lock, packages: {} })).toThrow(/agree/)
  })

  it.each([
    ['win32', 'alpha.yml', 'Collie-Setup-' + version + '.exe'],
    ['darwin', 'alpha-mac.yml', 'Collie-' + version + '-arm64.zip'],
    ['linux', 'alpha-linux.yml', 'Collie-' + version + '.AppImage']
  ])('checks %s updater payloads against the feed', async (platform, feed, url) => {
    const data = Buffer.from('synthetic installer')
    const sha512 = createHash('sha512').update(data).digest('base64')
    const files = [{ url, sha512, size: data.length }]
    writeFileSync(join(root, url), data)
    if (platform === 'darwin') writeFileSync(join(root, url.replace('.zip', '.dmg')), data)
    writeFileSync(join(root, feed), JSON.stringify({ version, path: url, files, sha512 }))
    await verifyFeed(root, version, platform)
    writeFileSync(join(root, url), Buffer.alloc(data.length))
    await expect(verifyFeed(root, version, platform)).rejects.toThrow(/integrity/)
  })

  it('preserves runtime signatures while signing the desktop executable and installer', () => {
    const { WinPackager } = require('app-builder-lib')
    const packager = { platformSpecificBuildOptions: {} }
    const runtime = join('collie-core', 'python', 'nanobot-tui.exe')
    mkdirSync(join(root, 'collie-core', 'python'), { recursive: true })
    mkdirSync(join(root, 'mcp-runtime'))
    writeFileSync(join(root, runtime), '')
    preserveRuntimeExecutables(packager, root)
    const shouldSign = (name: string) => WinPackager.prototype.shouldSignFile.call(packager, name)
    expect(shouldSign(join(root, runtime))).toBe(false)
    expect(shouldSign('Collie.exe')).toBe(true)
    expect(shouldSign('Collie-Setup-' + version + '.exe')).toBe(true)
  })
})
