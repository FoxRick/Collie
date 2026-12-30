const { createHash } = require('crypto')
const { createReadStream, readFileSync, statSync } = require('fs')
const { join } = require('path')

function verifyTag(tag, version, lock) {
  if (!version || tag !== 'v' + version || lock.version !== version ||
      lock.packages?.['']?.version !== version) {
    throw new Error('Release tag, package version and npm lock must agree.')
  }
}

async function verifyFeed(root, version, platform) {
  const { load } = require('js-yaml')
  const stem = 'Collie-' + version
  const targets = {
    win32: ['alpha.yml', 'Collie-Setup-' + version + '.exe'],
    darwin: ['alpha-mac.yml', stem + '-arm64.zip', stem + '-arm64.dmg'],
    linux: ['alpha-linux.yml', stem + '.AppImage']
  }
  const [feed, primary, secondary] = targets[platform]
  const metadata = load(readFileSync(join(root, feed), 'utf8'))
  const expected = new Set([primary])
  if (secondary) expected.add(secondary)
  for (const file of expected) {
    if (!statSync(join(root, file)).size) throw new Error('Empty artifact: ' + file)
  }
  if (metadata.version !== version || metadata.path !== primary ||
      !Array.isArray(metadata.files) || !metadata.files.some(file => file.url === primary)) {
    throw new Error('Unexpected version or update path in ' + feed)
  }
  for (const file of metadata.files) {
    if (!expected.delete(file.url)) throw new Error('Unexpected or duplicate update artifact')
    const path = join(root, file.url)
    const hash = createHash('sha512')
    for await (const chunk of createReadStream(path)) hash.update(chunk)
    if ((file.size !== undefined && file.size !== statSync(path).size) ||
        file.sha512 !== hash.digest('base64') ||
        (file.url === primary && metadata.sha512 !== file.sha512)) {
      throw new Error('Update integrity mismatch for ' + file.url)
    }
  }
}

module.exports = { verifyTag, verifyFeed }

if (require.main === module) {
  const { version } = require('../package.json')
  verifyTag(process.env.GITHUB_REF_NAME, version, require('../package-lock.json'))
  if (process.argv.includes('--artifacts')) {
    verifyFeed(join(__dirname, '..', 'dist'), version, process.platform).catch(error => {
      console.error(error.message)
      process.exitCode = 1
    })
  }
}
