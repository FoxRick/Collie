const { ensureProvenance } = require('./build-provenance.cjs')

const { readdirSync } = require('fs')
const { join, resolve } = require('path')

// The default Windows extraResources transformer re-signs .exe files.
// Preserve upstream signatures and the exact bytes checked against the wheel.
function preserveRuntimeExecutables(packager, stage) {
  const options = packager.platformSpecificBuildOptions
  const exclusions = new Set(options.signExts || [])
  for (const runtime of ['collie-core', 'mcp-runtime']) {
    for (const rel of readdirSync(join(stage, runtime), { recursive: true })) {
      if (/\.exe$/i.test(rel)) exclusions.add('!' + join(runtime, rel))
    }
  }
  options.signExts = [...exclusions]
}

exports.preserveRuntimeExecutables = preserveRuntimeExecutables
exports.default = async function beforePack(context) {
  // This hook protects direct electron-builder invocations as well as npm run dist.
  ensureProvenance()
  if (context.electronPlatformName === 'win32') {
    preserveRuntimeExecutables(context.packager, resolve(__dirname, '..', '.electron-bundle'))
  }
}
