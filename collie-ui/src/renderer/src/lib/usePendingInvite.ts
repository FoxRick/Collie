import { useEffect, useState } from 'react'

// Only an opaque local ID crosses the bridge on launch or sign-in.
export function usePendingInvite(): string | null {
  const [id, setId] = useState<string | null>(null)
  useEffect(() => {
    let generation = 0
    const check = async (): Promise<void> => {
      const current = ++generation
      const next = await window.account?.pendingInvite?.().catch(() => null)
      if (current === generation) setId(next ?? null)
    }
    const off = window.account?.onInviteChanged?.(check)
    void check()
    return () => { generation++; off?.() }
  }, [])
  return id
}
