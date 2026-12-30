import { createRequire } from 'node:module'
import { describe, expect, it } from 'vitest'

const require = createRequire(import.meta.url)
const { options, summarize, isolatedEnv } = require('./benchmark-packaged-core.cjs')

describe('Windows packaged core benchmark', () => {
  it('uses only a synthetic profile and does not forward arbitrary environment variables', () => {
    const env = isolatedEnv('isolated', 'resources', 'test-token')
    for (const key of ['HOME', 'USERPROFILE', 'COLLIE_HOME', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP']) {
      expect(env[key]).toBe('isolated')
    }
    expect(env.COLLIE_ACCOUNT_ID).toBe('synthetic-packaging-review')
    expect(env.COLLIE_IPC_TOKEN).toBe('test-token')
    expect(env.PYTHONDONTWRITEBYTECODE).toBe('1')
    expect(env).not.toHaveProperty('PYTHONPATH')
    expect(env).not.toHaveProperty('PYTHONHOME')
  })

  it('gates the worst warm pong separately from cold and accepts equality', () => {
    const { limits } = options(['--max-cold-ms', '900', '--max-warm-ms', '500',
      '--max-cpu-percent', '2.5', '--max-working-set-mib', '150'])
    const idle = { cpuPercent: 2.5, workingSetMiB: 150 }
    const cold = { pongMs: 900 }
    const warm = [{ pongMs: 500 }, { pongMs: 400 }]
    expect(summarize(cold, warm, idle, limits).passed).toBe(true)
    const report = summarize(cold, [{ readyMs: 100, pongMs: 501 }, ...warm],
      { cpuPercent: 3, workingSetMiB: 151 }, limits)
    expect(report.passed).toBe(false)
    expect(report.exceeded).toEqual(['warmMs', 'cpuPercent', 'workingSetMiB'])
    expect(summarize({ pongMs: 901 }, warm, idle, limits).exceeded).toEqual(['coldMs'])
  })

  it('keeps old package benchmarks explicit and rejects invalid measurement settings', () => {
    expect(options([]).packageVersion).toBeUndefined()
    expect(options(['--package-version', '0.8.0-alpha.1']).packageVersion).toBe('0.8.0-alpha.1')
    for (const args of [['--warm-runs', '0'], ['--warm-runs', '1.1'], ['--idle-ms', '99'],
      ['--max-cpu-percent', 'NaN'], ['--max-warm-ms', ''], ['--unknown']]) {
      expect(() => options(args)).toThrow()
    }
  })
})
