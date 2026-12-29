import { existsSync } from 'fs'
import { join } from 'path'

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
