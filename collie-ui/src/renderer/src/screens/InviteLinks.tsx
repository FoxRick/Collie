import { useEffect, useState } from 'react'
import type { InviteActions, InvitePreview } from '../../../shared/collaboration'
import type { CollaborationSession } from '../lib/collaboration'

export function PasteInvite(): React.JSX.Element {
  const [error, setError] = useState(false)
  return <form className="shared-create-row" onSubmit={async event => {
    event.preventDefault()
    const field = event.currentTarget.elements.namedItem('invite') as HTMLInputElement
    const value = field.value.trim()
    field.value = ''
    try { await window.account.stageInvite(value); setError(false) }
    catch { setError(true) }
  }}>
    <input name="invite" type="password" autoComplete="off" placeholder="Paste a Collie invite link"
      aria-label="Invitation link" required maxLength={100} onChange={() => setError(false)} />
    <button className="settings-button">Review</button>
    {error && <small role="alert">Check your link.</small>}
  </form>
}

export function InviteOwner({ api, session }: { api: InviteActions; session: CollaborationSession }): React.JSX.Element {
  const [accepted, setAccepted] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const manage = async (copy: boolean): Promise<void> => {
    setBusy(true)
    try {
      if (copy && session.membership_revision) {
        const expires = await api.copyInvite(session.id, session.membership_revision, accepted)
        setMessage('Link copied. Expires ' + new Date(expires).toLocaleString() + '.')
      } else if (!copy) {
        await api.revokeInvite(session.id)
        setMessage('Link revoked. Existing participants keep access.')
      }
      setAccepted(false)
    } catch (error) { setMessage((error as Error).message) }
    finally { setBusy(false) }
  }
  return <details className="invite-panel">
    <summary>Invite</summary>
    <p>Send privately. The first eligible account to join gets access. Copying replaces any previous link. It expires in 24 hours.</p>
    <label><input type="checkbox" checked={accepted} onChange={e => setAccepted(e.target.checked)} />
      I agree to share all published history, files and future messages with whoever joins using this link.</label>
    <div>
      <button className="settings-button" disabled={busy || !accepted || !session.membership_revision}
        onClick={() => void manage(true)}>Copy link</button>
      <button className="settings-button" disabled={busy} onClick={() => void manage(false)}>Revoke link</button>
    </div>
    {message && <p role="status">{message}</p>}
  </details>
}

export function ReviewInvite({ id, api, open }: {
  id: string; api: InviteActions; open: (sessionId: string) => Promise<void>
}): React.JSX.Element {
  const [info, setInfo] = useState<InvitePreview>()
  const [accepted, setAccepted] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, retry] = useState(0)
  useEffect(() => {
    let current = true
    setError('')
    setInfo(undefined)
    setAccepted(false)
    void api.previewInvite(id).then(result => {
      if (current) setInfo(result)
    }).catch(error => { if (current) setError(error.message) })
    return () => { current = false }
  }, [id, api, attempt])
  const join = async (): Promise<void> => {
    if (!info) return
    setBusy(true)
    try {
      const sessionId = info.joined ? info.sessionId : await api.joinInvite(info.receipt, accepted)
      await open(sessionId)
      await window.account.dismissInvite(id)
    } catch (error) { setError((error as Error).message) }
    finally { setBusy(false) }
  }
  return <section className="shared-card invite-panel">
    <h2>Conversation invitation</h2>
    {error ? <><p role="alert">{error}</p>
      <button className="settings-button" onClick={() => retry(attempt + 1)}>Try again</button></>
      : !info ? <p>Checking invitation…</p> : <>
        {info.joined ? <p>You already belong to this conversation.</p> : <>
          <p>{info.participants} participating or invited. Expires {new Date(info.expires).toLocaleString()}.</p>
          <p>Join only if you trust the sender. Participants can keep copies. Your organization display name or an assigned nickname will be visible. Your personal chats, tools and approvals stay private.</p>
          <label><input type="checkbox" checked={accepted} onChange={e => setAccepted(e.target.checked)} />
            I agree that current participants and anyone the owner invites later can read all published history, files and future messages.</label>
        </>}
        <button className="settings-button" disabled={busy || (!info.joined && !accepted)}
          onClick={() => void join()}>{info.joined ? 'Open conversation' : 'Join'}</button>
      </>}
    <button className="settings-button" disabled={busy} onClick={() => void window.account.dismissInvite(id)}>Dismiss</button>
  </section>
}
