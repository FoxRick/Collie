import { join } from 'path'
import { describe, expect, it } from 'vitest'
import { coreArguments, inspectDevPythonEnvironment } from './python-environment'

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
