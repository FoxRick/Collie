// Collie feature names stay stable across engine releases. These are hints for
// the desktop. The core still checks authorization on each individual command.
export const desktopCapabilities = ['temporary_chat', 'skills', 'subagents', 'routines', 'native_control'] as const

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
  if (typeof version !== 'string' || !/^\d+\.\d+\.\d+(?:\.post\d+)?$/.test(version) || version.length > 32) return
  if (!Array.isArray(capabilities) || !capabilities.every((name) => typeof name === 'string')) return
  return {
    source,
    version,
    capabilities: desktopCapabilities.filter((name) => capabilities.includes(name))
  }
}

export type Capability = EngineInfo['capabilities'][number]
export type EngineState = 'waiting' | 'legacy' | 'incompatible' | EngineInfo

export function supports(state: EngineState, name: Capability): boolean {
  if (typeof state === 'string') return state === 'legacy' && name !== 'native_control'
  // Protocol 1 on the adapted fork predates a separate routines flag.
  return state.capabilities.includes(name) || (state.source === 'vendored' && state.version === '0.2.2' && name === 'routines')
}

export function slashCapability(name: string): Capability | undefined {
  if (['skill', 'skills', 'create-skill'].includes(name)) return 'skills'
  if (['agent', 'agents'].includes(name)) return 'subagents'
}

export function commandCapability(type: string, payload: Record<string, unknown>): Capability | undefined {
  if (type === 'native_control') return 'native_control'
  if (type.startsWith('temporary_')) return 'temporary_chat'
  if (type.includes('_skill')) return 'skills'
  if (type.includes('_subagent') || payload.artifact_type === 'subagent') return 'subagents'
  if (type.includes('_routine') || type.includes('_automation')) return 'routines'
  if (type === 'chat' && typeof payload.content === 'string' && payload.content.trimStart().startsWith('/')) {
    return slashCapability(payload.content.trim().split(/\s+/, 1)[0].toLowerCase().replace(/^\//, ''))
  }
}
