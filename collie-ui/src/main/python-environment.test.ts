import { createHash } from 'crypto'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'fs'
import { tmpdir } from 'os'
import { join } from 'path'
import { describe, expect, it, vi } from 'vitest'
import { configureWindowsNode, coreArguments, inspectDevPythonEnvironment } from './python-environment'

describe('development Python environment inspection', () => {
  const root = join('C:', 'repo')
  const venv = join(root, '.venv-next')
  const python = join(venv, 'Scripts', 'python.exe')
  const config = join(venv, 'pyvenv.cfg')
  const sitePackages = join(venv, 'Lib', 'site-packages')

  it('loads the installed engine before the application source in both launch modes', () => {
    const args = coreArguments(45001)
    expect(args.slice(0, 4)).toEqual(['-I', '-B', '-u', '-c'])
    expect(args[4]).toMatch(/^import nanobot.*sys\.path\.insert.*collie_core\.runtime/)
    expect(args.slice(5)).toEqual(['--port', '45001'])
  })

  it('accepts a complete Windows venv', () => {
    const paths = new Set([python, config])
    expect(inspectDevPythonEnvironment(root, 'win32', (path) => paths.has(path))).toEqual({
      python,
      error: ''
    })
  })

  it('does not fall back to the previous development environment', () => {
    const legacy = join(root, 'collie-core', '.venv')
    expect(inspectDevPythonEnvironment(root, 'win32', path => path.startsWith(legacy)).python).toBeNull()
    expect(inspectDevPythonEnvironment(root, 'linux', path => path.startsWith(venv)).python)
      .toBe(join(venv, 'bin', 'python'))
  })

  it('explains how to repair a partial Windows venv', () => {
    const paths = new Set([sitePackages])
    const result = inspectDevPythonEnvironment(root, 'win32', (path) => paths.has(path))
    expect(result.python).toBeNull()
    expect(result.error).toContain('site-packages exists')
    expect(result.error).toContain('Python 3.12 -m venv')
  })
})

it('rejects missing or modified shared Node even with alternate executables on PATH', async () => {
  const root = mkdtempSync(join(tmpdir(), 'collie-node-'))
  try {
    const core = join(root, 'collie-core')
    const driver = join(core, 'python', 'Lib', 'site-packages', 'playwright', 'driver')
    mkdirSync(driver, { recursive: true })
    writeFileSync(join(root, 'node.exe'), 'alternate')
    const env = { Path: root, PLAYWRIGHT_NODEJS_PATH: join(root, 'node.exe') }
    await expect(configureWindowsNode(env, core)).rejects.toThrow(/ENOENT/)
    writeFileSync(join(driver, 'node.exe'), 'modified')
    await expect(configureWindowsNode(env, core)).rejects.toThrow(/Unexpected Node/)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

it('verifies the entire driver with one reusable read buffer, including a short final read', async () => {
  const root = mkdtempSync(join(tmpdir(), 'collie-driver-'))
  const driver = join(root, 'python', 'Lib', 'site-packages', 'playwright', 'driver')
  const bytes = Buffer.alloc(8 * 1024 * 1024 + 17, 0x61)
  bytes[bytes.length - 1] = 0x7a
  const expected = createHash('sha256').update(bytes).digest('hex')
  const prototype = Object.getPrototypeOf(createHash('sha256'))
  const update = vi.spyOn(prototype, 'update')
  const digest = vi.spyOn(prototype, 'digest')
  try {
    mkdirSync(driver, { recursive: true })
    writeFileSync(join(driver, 'node.exe'), bytes)
    await expect(configureWindowsNode({}, root)).rejects.toThrow(/Unexpected Node/)
    expect(digest.mock.results[0]?.value).toBe(expected)
    const chunks = update.mock.calls.map(([chunk]) => chunk as Buffer)
    expect(chunks.length).toBeGreaterThan(1)
    expect(new Set(chunks.map(chunk => chunk.buffer)).size).toBe(1)
  } finally {
    update.mockRestore()
    digest.mockRestore()
    rmSync(root, { recursive: true, force: true })
  }
})

it('puts verified Node first while preserving the Windows search path regardless of case', async () => {
  const root = mkdtempSync(join(tmpdir(), 'collie-path-'))
  const driver = join(root, 'python', 'Lib', 'site-packages', 'playwright', 'driver')
  const digest = vi.spyOn(Object.getPrototypeOf(createHash('sha256')), 'digest')
    .mockReturnValueOnce('d702daa815eabbff763c7d3808e235cf031cf2ca70211b56847bc72f51e240e5')
  try {
    mkdirSync(driver, { recursive: true })
    writeFileSync(join(driver, 'node.exe'), 'fixture')
    const env = { PaTh: 'previous', Node_Options: 'unset', node_PATH: 'unset', playwright_nodejs_path: 'unset' }
    await configureWindowsNode(env, root)
    expect(env).toEqual({ PATH: driver + ';previous', PLAYWRIGHT_NODEJS_PATH: join(driver, 'node.exe') })
  } finally {
    digest.mockRestore()
    rmSync(root, { recursive: true, force: true })
  }
})
