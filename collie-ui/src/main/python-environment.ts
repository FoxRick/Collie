import { createHash } from 'crypto'
import { existsSync } from 'fs'
import { open } from 'fs/promises'
import { join } from 'path'

// Playwright 1.64.1 win_amd64, Node 24.22.1. Also pinned in packaged_probe.py.
const nodeDigest = 'd702daa815eabbff763c7d3808e235cf031cf2ca70211b56847bc72f51e240e5'

export async function configureWindowsNode(env: NodeJS.ProcessEnv, core: string): Promise<void> {
  const driver = join(core, 'python', 'Lib', 'site-packages', 'playwright', 'driver')
  const node = join(driver, 'node.exe')
  const hash = createHash('sha256')
  // Electron can retain a stream's worth of allocated chunks until the next GC.
  // Hash.update consumes each slice synchronously, so one read buffer suffices.
  const buffer = Buffer.alloc(1024 * 1024)
  const file = await open(node, 'r')
  try {
    for (;;) {
      const { bytesRead } = await file.read(buffer, 0, buffer.length, null)
      if (!bytesRead) break
      hash.update(buffer.subarray(0, bytesRead))
    }
  } finally {
    await file.close()
  }
  if (hash.digest('hex') !== nodeDigest) throw new Error('Unexpected Node executable')

  // Windows names are case-insensitive, but a spread copy of process.env is not.
  const pathKey = Object.keys(env).find((key) => /^path$/i.test(key))
  const path = env.PATH ?? (pathKey && env[pathKey])
  for (const key of Object.keys(env)) {
    if (/^(path|playwright_nodejs_path|node_options|node_path)$/i.test(key)) delete env[key]
  }
  env.PATH = path ? driver + ';' + path : driver
  env.PLAYWRIGHT_NODEJS_PATH = node
}

type Exists = (path: string) => boolean

export interface DevPythonEnvironment {
  python: string | null
  error: string
}

export function inspectDevPythonEnvironment(
  repoRoot: string,
  platform: NodeJS.Platform = process.platform,
  exists: Exists = existsSync
): DevPythonEnvironment {
  const venv = join(repoRoot, '.venv-next')
  const config = join(venv, 'pyvenv.cfg')
  const python =
    platform === 'win32' ? join(venv, 'Scripts', 'python.exe') : join(venv, 'bin', 'python')
  const sitePackages =
    platform === 'win32' ? join(venv, 'Lib', 'site-packages') : join(venv, 'lib')

  if (exists(python) && exists(config)) return { python, error: '' }

  if (exists(sitePackages) && (!exists(python) || !exists(config))) {
    return {
      python: null,
      error:
        'The .venv-next environment is incomplete: site-packages exists, but the ' +
        'Python executable or pyvenv.cfg is missing. Recreate it with Python 3.12 -m venv.'
    }
  }

  return {
    python: null,
    error:
      'Python core not found. Create .venv-next with Python 3.12 and install the reviewed upstream dependencies.'
  }
}

// Resolve the wheel in isolated mode before making the Collie application
// directory importable. Never fall back to a checkout or a user-site engine.
export function coreArguments(port: number): string[] {
  return [
    '-I', '-B', '-u', '-c',
    "import nanobot, os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module('collie_core.runtime', run_name='__main__')",
    '--port', String(port)
  ]
}
