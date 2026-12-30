import { useSyncExternalStore } from 'react'
import type { EngineState } from '../../../shared/engine'

let state: EngineState = 'waiting'
const listeners = new Set<() => void>()

export function setEngine(next: EngineState): void {
  state = next
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useEngine(): EngineState {
  return useSyncExternalStore(subscribe, () => state)
}
