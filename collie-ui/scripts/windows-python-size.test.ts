import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { describe, expect, it } from 'vitest'

const require = createRequire(import.meta.url)
const { isWindowsDevelopmentFile, measureWindowsDevelopmentFiles } =
  require('./windows-python-size.cjs') as {
    isWindowsDevelopmentFile: (directory: string, path: string) => boolean
    measureWindowsDevelopmentFiles: (root: string) => { files: number, bytes: number }
  }

describe('Windows Python packaging', () => {
  it('prunes only the selected CPython development paths', () => {
    for (const path of ['test', 'test\\support\\__init__.py', 'idlelib', 'turtledemo/demo.py']) {
      expect(isWindowsDevelopmentFile('Lib', path)).toBe(true)
    }
    for (const path of [
      '', 'unittest', 'doctest.py', 'testdata', 'tkinter', 'turtle.py', 'ensurepip',
      'site-packages/nanobot/test/data', 'site-packages/playwright/driver/node.exe',
      'site-packages/nanobot_ai.dist-info/RECORD'
    ]) {
      expect(isWindowsDevelopmentFile('Lib', path)).toBe(false)
    }
    expect(isWindowsDevelopmentFile('tcl', 'test')).toBe(false)
    expect(isWindowsDevelopmentFile('DLLs', '_ctypes_test.pyd')).toBe(true)
    expect(isWindowsDevelopmentFile('DLLs', '_testcapi.pyd')).toBe(true)
    for (const path of ['_ctypes.pyd', '_tkinter.pyd', 'tk86t.dll', '_testother.pyd']) {
      expect(isWindowsDevelopmentFile('DLLs', path)).toBe(false)
    }
  })

  it('counts only additional savings beyond existing cache exclusions', () => {
    const root = mkdtempSync(join(tmpdir(), 'collie-python-size-'))
    try {
      for (const path of [
        'Lib/test/support/data', 'DLLs/_testbuffer.pyd', 'Lib/test/__pycache__/data',
        'Lib/test/data.pyc', 'Lib/test/data.pyo', 'Lib/site-packages/test/data'
      ]) {
        mkdirSync(dirname(join(root, path)), { recursive: true })
        writeFileSync(join(root, path), 'abc')
      }
      expect(measureWindowsDevelopmentFiles(root)).toEqual({ files: 2, bytes: 6 })
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })
})
