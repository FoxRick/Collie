const { existsSync } = require('node:fs')
const { resolve } = require('node:path')
const { spawnSync } = require('node:child_process')

const ui = resolve(__dirname, '..')
const python = ['../collie-core/.venv', '../.venv-next']
  .map(dir => resolve(ui, dir, process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'))
  .find(path => existsSync(path))
if (!python) {
  console.error('Set up collie-core/.venv with the test dependencies in collie-core/README.md first.')
  process.exit(1)
}

function run(program, args) {
  const result = spawnSync(program, args, { cwd: ui, stdio: 'inherit', windowsHide: true })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status ?? 1)
}

// Run sequentially to keep peak memory and worker count small on a laptop.
run(python, ['-I', '-B', '../tools/fast_e2e.py'])
run(process.execPath, [
  resolve(ui, 'node_modules/vitest/vitest.mjs'), 'run', '--maxWorkers=2',
  'src/renderer/src/App.account.test.tsx', 'src/main/python-account.test.ts',
  'scripts/installer.test.ts', 'scripts/windows-python-size.test.ts', 'scripts/benchmark-packaged-core.test.ts'
])
