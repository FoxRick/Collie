import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { it } from 'vitest'

it('blocks remote TCP before lookup and preserves loopback and local IPC', () => {
  // The guard patches a global prototype. Keep the patch and the fake
  // transport in a disposable process, even when the parent preloads it.
  execFileSync(process.execPath, ['-e', `
    const assert = require('node:assert/strict')
    const { Socket } = require('node:net')
    Socket.prototype.connect = () => 'local'
    require('./offline-network.cjs')
    const socket = new Socket()
    const blocked = /External network disabled/
    assert.throws(() => socket.connect(443, 'example.invalid'), blocked)
    assert.throws(() => socket.connect({ host: '192.0.2.1', port: 443 }), blocked)
    assert.throws(() => socket.connect([{ host: 'example.invalid', port: 443 }]), blocked)
    assert.equal(socket.connect(80, '127.0.0.1'), 'local')
    assert.equal(socket.connect({ host: '::1', port: 80 }), 'local')
    assert.equal(socket.connect({ path: 'local-ipc' }), 'local')
  `], { cwd: fileURLToPath(new URL('.', import.meta.url)), env: { ...process.env, NODE_OPTIONS: '' } })
})
