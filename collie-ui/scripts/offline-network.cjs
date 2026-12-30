// Test process and its Node workers only. Reject remote TCP before DNS lookup.
// Keep local IPC pipes available to Vitest and its workers.
const { Socket } = require('node:net')
const connect = Socket.prototype.connect
Socket.prototype.connect = function (...args) {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0]
  const host = typeof first === 'object' ? first.host : args[1]
  if (typeof host === 'string' && !['localhost', '127.0.0.1', '::1'].includes(host)) {
    throw new Error('External network disabled in offline tests')
  }
  return connect.apply(this, args)
}
