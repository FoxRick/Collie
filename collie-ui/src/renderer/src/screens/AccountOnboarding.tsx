import { useEffect, useState, type ReactNode } from 'react'
import { PasteInvite } from './InviteLinks'
import { usePendingInvite } from '../lib/usePendingInvite'
import CollieFace from '../components/CollieFace'

export default function AccountOnboarding({ children }: { children: ReactNode }): React.JSX.Element {
  const invitation = usePendingInvite()
  const preview = window.account?.isolatedPreview
  const pilot = window.account?.authenticatedPilot
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (preview) return
    let current = true
    let notified = false
    const off = window.account?.onDesktopAccessChanged((next) => {
      notified = true
      setAllowed(next)
      setError(next ? '' : 'Sign in to continue using Collie.')
    })
    const check = async (): Promise<void> => {
      try {
        const next = await window.account?.desktopAccess()
        if (current && !notified) setAllowed(next === true)
      } catch {
        if (current && !notified) {
          setAllowed(false)
          setError('Collie could not check your sign-in. Please try again.')
        }
      }
    }
    void check()
    return () => { current = false; off?.() }
  }, [preview])

  async function signIn(): Promise<void> {
    setBusy(true)
    setError('')
    try {
      const account = await window.account.startSignIn()
      if (!account.signedIn) setError("Sign-in didn't finish. Please try again.")
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : "Sign-in didn't finish. Please try again."
      setError(message.replace(/^Error invoking remote method '[^']+': Error: /, ''))
    } finally {
      setBusy(false)
      setCancelling(false)
    }
  }

  if (preview) {
    return (
      <main className="onboarding-shell flex h-full flex-col items-center justify-center px-6 text-center">
        <CollieFace size={80} />
        <h1 className="mt-3 text-2xl font-semibold">Collie Next Preview</h1>
        <p className="mt-3 max-w-md text-sm" style={{ color: 'var(--collie-text-muted)' }}>
          This preview uses separate storage. Sign-in, external links and updates are disabled.
          Open your regular Collie app to use your account and chats.
        </p>
      </main>
    )
  }

  if (allowed) return <>{children}</>

  return (
    <div className="onboarding-shell flex h-full flex-col overflow-y-auto">
      <div className="collie-header h-14 shrink-0" />
      <main className="onboarding-panel mx-auto flex w-full max-w-xl flex-1 flex-col justify-center gap-4 px-6 py-10">
        <div className="onboarding-hero mb-2 text-center">
          <div className="flex justify-center"><CollieFace size={80} /></div>
          <h1 className="mt-3 text-2xl font-semibold">{pilot ? 'Sign in to Collie Next Pilot' : 'Sign in to Collie'}</h1>
          <p className="mt-2" style={{ color: 'var(--collie-text-muted)' }}>
            {pilot
              ? 'This pilot uses a separate profile and opens the regular Collie sign-in page. Use a test account. Updates, usage metrics and cloud sync are disabled.'
              : 'Your browser will open heycollie.com. A Collie account is free.'}
          </p>
        </div>
        <button
          type="button"
          className="rounded-xl px-5 py-3 font-medium disabled:opacity-50"
          style={{ background: 'var(--collie-btn-primary-bg)', color: 'var(--collie-btn-primary-text)' }}
          disabled={allowed === null || busy}
          onClick={() => void signIn()}
        >
          {allowed === null ? 'Checking your account…' : busy ? 'Check your browser…' : 'Sign in or create an account'}
        </button>
        {invitation ? <p role="status">Invitation saved for review after sign-in. You choose whether to join.{' '}
          <button onClick={() => void window.account.dismissInvite(invitation)}>Dismiss</button></p>
          : <details className="invite-panel"><summary>Have an invite link?</summary><PasteInvite /></details>}
        {busy && (
          <>
            <p role="status" className="text-center text-sm">
              Enter your email in the browser. Open the link in your inbox on this computer, then return to Collie.
            </p>
            <button
              type="button"
              className="self-center px-2 py-1 text-sm underline"
              disabled={cancelling}
              onClick={() => {
                setCancelling(true)
                void window.account.cancelSignIn().catch(() => setCancelling(false))
              }}
            >
              Cancel sign-in
            </button>
          </>
        )}
        {error && <p role="alert" className="text-center text-sm">{error}</p>}
        <p className="text-center text-sm" style={{ color: 'var(--collie-text-muted)' }}>
          Your personal chats, settings, and model connections stay on this computer.
        </p>
      </main>
    </div>
  )
}
