import { useEffect, useState } from 'react'

type Status = Awaited<ReturnType<NonNullable<Window['account']>['inferenceStatus']>>

export default function ManagedInferenceCard({ onActivated }: {
  onActivated: () => void | Promise<void>
}): React.JSX.Element | null {
  const [status, setStatus] = useState<Status | null>(null)
  const [refreshId, setRefreshId] = useState(0)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const checking = !status && !notice
  useEffect(() => {
    let current = true
    async function checkAllowance(): Promise<void> {
      try {
        const next = await window.account.inferenceStatus()
        if (current) setStatus(next)
      } catch {
        if (current) setNotice('Collie AI is unavailable. Your own providers still work.')
      }
    }
    void checkAllowance()
    return () => { current = false }
  }, [refreshId])
  function refresh(): void {
    setStatus(null)
    setNotice('')
    setRefreshId((id) => id + 1)
  }
  const connect = async (): Promise<void> => {
    setBusy(true)
    setNotice('')
    try {
      const result = await window.account.useInference()
      if (!result.configured) throw new Error(result.error || 'Collie AI could not connect.')
      await onActivated()
    } catch (e) { setNotice(e instanceof Error ? e.message : 'Please try again.') }
    finally { setBusy(false) }
  }
  // A build without an endpoint cannot offer Collie AI — don't show a dead
  // card in front of the onboarding options that actually work.
  if (status && !status.configured) return null
  return (
    <section className="settings-card" aria-label="Collie AI">
      <h3>Collie AI</h3>
      {checking && <p role="status">Checking included AI availability…</p>}
      {status && <p>{status.message}</p>}
      {status?.signedIn && status.limit > 0 && (
        <p>{status.remaining.toLocaleString()} of {status.limit.toLocaleString()} included allowance left
          {status.resetsAt ? ' · Resets ' + new Date(status.resetsAt).toLocaleDateString() : ''}</p>
      )}
      <p className="text-sm">Your own provider connections stay saved. Collie AI never switches to a paid provider automatically.</p>
      <div className="flex gap-2">
        <button type="button" className="secondary-button" disabled={busy || !status?.signedIn || !status.available} onClick={() => void connect()}>
          {busy ? 'Connecting…' : 'Use Collie AI'}
        </button>
        <button type="button" className="secondary-button" disabled={busy || checking} onClick={refresh}>
          Refresh allowance
        </button>
      </div>
      {notice && <p role="status">{notice}</p>}
    </section>
  )
}
