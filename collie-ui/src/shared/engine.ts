// Collie feature names stay stable across engine releases. These are hints for
// the desktop. The core still checks authorization on each individual command.
const desktopCapabilities = ['temporary_chat', 'skills', 'subagents'] as const

export interface EngineInfo {
  source: 'vendored' | 'upstream'
  version: string
  capabilities: (typeof desktopCapabilities)[number][]
}

/** Project only the known, public fields of the protocol 1 ready extension. */
export function parseEngineInfo(raw: unknown): EngineInfo | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return
  const { source, version, capabilities } = raw as Record<string, unknown>
  if (source !== 'vendored' && source !== 'upstream') return
  if (typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version) || version.length > 32) return
  if (!Array.isArray(capabilities) || !capabilities.every((name) => typeof name === 'string')) return
  return {
    source,
    version,
    capabilities: desktopCapabilities.filter((name) => capabilities.includes(name))
  }
}
