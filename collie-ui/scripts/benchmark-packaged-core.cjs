// Windows, Node 22+. Run from collie-ui with node scripts/benchmark-packaged-core.cjs.
// Cold = first launch in a new profile. Warm = new processes reusing that profile.
// OS caches are untouched. Times include spawning Python, exclude setup and teardown.
const { execFile, spawn } = require('node:child_process')
const { randomBytes } = require('node:crypto')
const { once } = require('node:events')
const { mkdirSync, mkdtempSync, readFileSync, rmSync } = require('node:fs')
const { createServer } = require('node:net')
const { resolve } = require('node:path')
const { createInterface } = require('node:readline')
const { parseArgs, promisify } = require('node:util')
const { validateProvenance, packagedFileName } = require('./build-provenance.cjs')

function options(args) {
  const { values } = parseArgs({ args, options: {
    'package-version': { type: 'string' },
    'warm-runs': { type: 'string', default: '2' },
    'idle-ms': { type: 'string', default: '1000' },
    'max-cold-ms': { type: 'string', default: '30000' },
    'max-warm-ms': { type: 'string', default: '30000' },
    'max-cpu-percent': { type: 'string' },
    'max-working-set-mib': { type: 'string' }
  } })
  const packageVersion = values['package-version']
  delete values['package-version']
  for (const [key, value] of Object.entries(values)) {
    if (!/^\d+(\.\d+)?$/.test(value) || !Number.isFinite(Number(value))) {
      throw new Error('Invalid --' + key)
    }
  }
  const warmRuns = Number(values['warm-runs'])
  const idleMs = Number(values['idle-ms'])
  if (!Number.isInteger(warmRuns) || warmRuns < 1 || warmRuns > 100) throw new Error('Use 1–100 warm runs.')
  if (!Number.isInteger(idleMs) || idleMs < 100 || idleMs > 60000) throw new Error('Use 100–60000 idle ms.')
  const limits = { coldMs: Number(values['max-cold-ms']), warmMs: Number(values['max-warm-ms']) }
  if (values['max-cpu-percent']) limits.cpuPercent = Number(values['max-cpu-percent'])
  if (values['max-working-set-mib']) limits.workingSetMiB = Number(values['max-working-set-mib'])
  return { warmRuns, idleMs, limits, packageVersion }
}

function summarize(cold, warm, idle, limits) {
  // Gate on the slowest authenticated pong, including startup and ready negotiation.
  const metrics = { coldMs: cold.pongMs, warmMs: Math.max(...warm.map(run => run.pongMs)),
    cpuPercent: idle.cpuPercent, workingSetMiB: idle.workingSetMiB }
  const exceeded = Object.keys(limits).filter(key => metrics[key] > limits[key])
  return { cold, warm, idle, metrics, limits, exceeded, passed: exceeded.length === 0 }
}

function isolatedEnv(home, resources, token) {
  const { SystemRoot, PATH, COMSPEC, PATHEXT } = process.env
  return {
    SystemRoot, PATH, COMSPEC, PATHEXT,
    HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home, TEMP: home, TMP: home,
    COLLIE_HOME: home, COLLIE_ACCOUNT_ID: 'synthetic-packaging-review',
    COLLIE_IPC_TOKEN: token, COLLIE_MCP_RUNTIME_ROOT: resolve(resources, 'mcp-runtime'),
    PYTHONNOUSERSITE: '1', PYTHONDONTWRITEBYTECODE: '1'
  }
}

async function freshPort() {
  const server = createServer().listen(0, '127.0.0.1')
  await once(server, 'listening')
  const port = server.address().port
  await new Promise(done => server.close(done))
  return port
}

// One logical CPU = 100%. Only the packaged Python process, no Electron or helpers.
async function sampleIdle(pid, idleMs) {
  const script = [
    "$ErrorActionPreference = 'Stop'",
    '$p = Get-Process -Id ' + pid,
    '$cpu = $p.TotalProcessorTime.TotalMilliseconds',
    '$timer = [Diagnostics.Stopwatch]::StartNew()',
    'Start-Sleep -Milliseconds ' + idleMs,
    '$p.Refresh()',
    '$used = $p.TotalProcessorTime.TotalMilliseconds - $cpu',
    '$ms = $timer.Elapsed.TotalMilliseconds',
    '@{durationMs=$ms;cpuPercent=100*$used/$ms;workingSetMiB=$p.WorkingSet64/1MB} | ConvertTo-Json -Compress'
  ].join('\n')
  const { stdout } = await promisify(execFile)(
    resolve(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe'),
    ['-NoProfile', '-NonInteractive', '-Command', script],
    { windowsHide: true, timeout: idleMs + 10000 }
  )
  const idle = JSON.parse(stdout)
  if (![idle.durationMs, idle.cpuPercent, idle.workingSetMiB].every(Number.isFinite)) {
    throw new Error('Invalid Windows process counters.')
  }
  return idle
}

async function launch(resources, home, version, idleMs) {
  const core = resolve(resources, 'collie-core')
  const port = await freshPort()
  const token = randomBytes(32).toString('hex')
  const env = isolatedEnv(home, resources, token)
  const start = performance.now()
  const elapsed = () => Math.round(performance.now() - start)
  const child = spawn(resolve(core, 'python/python.exe'),
    ['-B', '-m', 'collie_core.runtime', '--port', String(port)],
    { cwd: core, env, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'] })
  const closed = new Promise(done => child.once('close', done))
  const lines = createInterface({ input: child.stdout })
  let socket, timer
  try {
    const timings = await new Promise((done, reject) => {
      const fail = message => reject(new Error(message))
      child.once('error', () => fail('Could not start packaged Python.'))
      child.once('exit', () => fail('Core exited before pong.'))
      timer = setTimeout(() => fail('Core startup or ping timed out.'), 45000)
      lines.on('line', line => {
        if (line.startsWith('COLLIE_FATAL')) return fail('Core reported COLLIE_FATAL.')
        if (socket || !line.startsWith('COLLIE_READY')) return
        const readyMs = elapsed()
        let payload
        try { payload = JSON.parse(line.slice('COLLIE_READY'.length)) } catch {}
        if (payload?.port !== port) return fail('Invalid COLLIE_READY port.')
        const protocol = 'collie-' + token
        socket = new WebSocket('ws://127.0.0.1:' + port, [protocol])
        socket.onerror = () => fail('WebSocket failed.')
        socket.onclose = () => fail('WebSocket closed before pong.')
        socket.onopen = () => {
          if (socket.protocol !== protocol) return fail('Authentication failed.')
          socket.send(JSON.stringify({ type: 'ping', id: 'benchmark' }))
        }
        let authenticatedReadyMs
        socket.onmessage = event => {
          let frame
          try { frame = JSON.parse(event.data) } catch {}
          if (frame?.type === 'ready') {
            if (frame.protocol !== 1 || frame.engine?.source !== 'upstream' || frame.engine.version !== version) {
              return fail('Unexpected protocol or engine.')
            }
            authenticatedReadyMs = elapsed()
          } else if (frame?.id === 'benchmark') {
            if (authenticatedReadyMs === undefined || frame.type !== 'ok' || frame.data?.pong !== true) {
              return fail('Expected authenticated ready then pong.')
            }
            done({ readyMs, authenticatedReadyMs, pongMs: elapsed() })
          }
        }
      })
    })
    clearTimeout(timer)
    const idle = idleMs ? await sampleIdle(child.pid, idleMs) : undefined
    return { timings, idle }
  } finally {
    clearTimeout(timer)
    lines.close()
    socket?.close()
    child.kill()
    await closed
  }
}

async function benchmark(args) {
  const { warmRuns, idleMs, limits, packageVersion } = options(args)
  if (process.platform !== 'win32') throw new Error('Requires Windows.')
  const resources = resolve(process.env.COLLIE_PACKAGED_RESOURCES || resolve(__dirname, '../dist/win-unpacked/resources'))
  const provenance = validateProvenance(
    JSON.parse(readFileSync(resolve(resources, packagedFileName), 'utf8')), packageVersion
  )
  const version = readFileSync(resolve(__dirname, '../../tools/nanobot-candidate.txt'), 'utf8')
    .match(/^nanobot-ai==(\S+)/m)?.[1]
  if (!version) throw new Error('Missing candidate version.')
  const root = resolve(__dirname, '../../.pytest-tmp')
  mkdirSync(root, { recursive: true })
  const home = mkdtempSync(resolve(root, 'core-benchmark-'))
  try {
    const cold = await launch(resources, home, version)
    const warm = []
    let idle
    for (let i = 1; i <= warmRuns; i++) {
      const run = await launch(resources, home, version, i === warmRuns ? idleMs : 0)
      warm.push(run.timings)
      idle = run.idle
    }
    return { provenance, engineVersion: version, ...summarize(cold.timings, warm, idle, limits) }
  } finally {
    rmSync(home, { recursive: true, force: true, maxRetries: 3 })
  }
}

module.exports = { options, summarize, isolatedEnv }
if (require.main === module) {
  benchmark(process.argv.slice(2)).catch(error => ({ passed: false, error: error.message }))
    .then(report => {
      console.log(JSON.stringify(report, null, 2))
      if (!report.passed) process.exitCode = 1
    })
}
