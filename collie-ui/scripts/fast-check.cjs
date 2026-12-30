const { existsSync, mkdtempSync, rmSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { resolve } = require('node:path')
const { spawn } = require('node:child_process')

const ui = resolve(__dirname, '..')
const core = resolve(ui, '../collie-core')
const python = ['../collie-core/.venv', '../.venv-next']
  .map(dir => resolve(ui, dir, process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'))
  .find(path => existsSync(path))
const [tier = 'quick', report, count = '30'] = process.argv.slice(2)
const iterations = Number(count)
if (tier === 'soak' && (!Number.isInteger(iterations) || iterations < 1 || iterations > 100)) {
  throw Error('Soak iterations must be between 1 and 100')
}
if (!python) throw Error('Set up a test environment following collie-core/README.md first.')
if (!['quick', 'pr', 'full', 'renderer', 'soak'].includes(tier)) throw Error('Unknown test tier')

const focused = [
  'scripts/offline-network.test.ts',
  'src/renderer/src/App.account.test.tsx', 'src/main/python-account.test.ts',
  'scripts/installer.test.ts', 'scripts/windows-python-size.test.ts', 'scripts/benchmark-packaged-core.test.ts'
]
const started = performance.now()
const steps = []
const elapsed = start => Math.round(performance.now() - start)

async function run(name, program, args, cwd = ui) {
  const home = mkdtempSync(resolve(tmpdir(), 'collie-qa-'))
  const env = {}
  for (const key of ['PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'LANG']) {
    if (process.env[key]) env[key] = process.env[key]
  }
  for (const key of ['HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR',
    'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'COLLIE_PREVIEW_ROOT', 'COLLIE_OAUTH_ROOT']) {
    env[key] = home
  }
  env.COLLIE_HOME = resolve(home, 'core')
  env.NODE_OPTIONS = '--require="' + resolve(__dirname, 'offline-network.cjs').replaceAll('\\', '/') + '"'
  const start = performance.now()
  let passed = false
  try {
    await new Promise((accept, reject) => {
      const child = spawn(program, args, { cwd, env, stdio: 'inherit', windowsHide: true })
      child.once('error', reject)
      child.once('close', code => code === 0 ? accept() : reject(Error(name + ' failed (' + code + ')')))
    })
    passed = true
  } finally {
    steps.push({ name, passed, ms: elapsed(start) })
    rmSync(home, { recursive: true, force: true, maxRetries: 5 })
  }
}

const chat = renderer => run(renderer ? 'renderer' : 'ipc', python,
  ['-I', '-B', '../tools/fast_e2e.py', ...(renderer ? ['--renderer', process.execPath] : [])])
const vitest = files => run('vitest', process.execPath, [
  'node_modules/vitest/vitest.mjs', 'run', '--maxWorkers=2', '--testTimeout=15000',
  '--exclude=scripts/offline-renderer.test.tsx', ...files
])

async function desktop() {
  if (tier === 'quick') return vitest(focused)
  await vitest(tier === 'full' ? [] : [...focused, 'core-client.test', 'renderer-recovery',
    'secrets.test', 'account-auth.test', 'ChatScreen', 'ChatInput.test', 'lib/ipc.test', 'lib/stream.test'])
  for (const project of ['web', 'node']) {
    await run('tsc-' + project, process.execPath, [
      'node_modules/typescript/bin/tsc', '--noEmit', '-p', 'tsconfig.' + project + '.json'
    ])
  }
  await run('feedback', process.execPath, ['--test', '../tools/feedback/worker.test.mjs'])
}

async function backend() {
  await chat(false)
  if (tier === 'quick') return
  await chat(true)
  await run('boundary', python, ['../tools/check_engine_boundary.py'], core)
  await run('pytest', python, ['-I', '../tools/offline_pytest.py', '-q', ...(tier === 'full' ? ['tests'] : [
    'tests/collie/test_ipc.py', 'tests/collie/test_ipc_contract.py', 'tests/collie/test_ipc_startup.py',
    'tests/collie/test_permission_operations.py', 'tests/collie/test_provider_configuration.py',
    'tests/tools/test_offline_network.py'
  ])], core)
}

async function main() {
  if (tier === 'renderer' || tier === 'soak') {
    for (let i = 0; i < (tier === 'soak' ? iterations : 1); i++) await chat(true)
    return
  }
  // Wait for both lanes even on failure so cleanup and timings are complete.
  const results = await Promise.allSettled([desktop(), backend()])
  for (const result of results) if (result.status === 'rejected') throw result.reason
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
}).finally(() => {
  const summary = { tier, passed: !process.exitCode, ms: elapsed(started), steps }
  if (tier === 'soak' && summary.passed) {
    const times = steps.map(step => step.ms).sort((a, b) => a - b)
    const percentile = p => times[Math.ceil(p * times.length) - 1]
    summary.launchToPersistenceMs = { p50: percentile(0.5), p95: percentile(0.95), worst: times.at(-1) }
  }
  console.log(JSON.stringify(summary))
  if (report) writeFileSync(report, JSON.stringify(summary, null, 2) + '\n', { flag: 'wx' })
})
