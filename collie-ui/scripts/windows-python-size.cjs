const { readdirSync, statSync } = require('node:fs')
const { join } = require('node:path')

// Only match CPython's own paths. Dependencies may use test directories as
// runtime resources, and the reviewed wheel must remain byte-for-byte intact.
function isWindowsDevelopmentFile(directory, relativePath) {
  const path = relativePath.replaceAll('\\', '/')
  if (directory === 'Lib') return /^(test|idlelib|turtledemo)(\/|$)/i.test(path)
  return directory === 'DLLs' &&
    /^(_ctypes_test|_test(buffer|capi|clinic|console|importmultiple|internalcapi|multiphase|singlephase))\.pyd$/i.test(path)
}

// Read-only comparison against the previous staging rules. No extra traversal
// during builds. Run with the Python installation or unpacked python directory.
function measureWindowsDevelopmentFiles(root) {
  let files = 0
  let bytes = 0
  function visit(directory, rel) {
    const source = join(root, directory, rel)
    for (const entry of readdirSync(source, { withFileTypes: true })) {
      const path = join(rel, entry.name)
      if (!isWindowsDevelopmentFile(directory, path)) continue
      if (entry.name === '__pycache__' || /\.py[co]$/.test(entry.name)) continue
      if (entry.isDirectory()) visit(directory, path)
      else if (entry.isFile()) {
        files++
        bytes += statSync(join(source, entry.name)).size
      }
    }
  }
  for (const directory of ['Lib', 'DLLs']) visit(directory, '')
  return { files, bytes }
}

if (require.main === module) {
  if (!process.argv[2]) throw new Error('Usage: node windows-python-size.cjs <python-home>')
  console.log(JSON.stringify(measureWindowsDevelopmentFiles(process.argv[2])))
}

module.exports = { isWindowsDevelopmentFile, measureWindowsDevelopmentFiles }
