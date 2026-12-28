import { useEffect, useState } from 'react'
import { Workflow, X } from 'lucide-react'
import { REMEMBER_PILL_DURATION_MS } from '../lib/rememberPill'

// Refer to the workflow in this chat without copying any part of the transcript.
export const SKILL_REQUEST =
  '/create-skill Turn the task we just completed into reusable steps. Use placeholders for inputs and omit private details, names, file paths, links, and secrets. Ask me if anything is unclear.'

export default function SaveSkillPill({ onDismiss }: { onDismiss: () => void }): React.JSX.Element {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)

  useEffect(() => {
    if (hovered || focused) return
    const timer = window.setTimeout(onDismiss, REMEMBER_PILL_DURATION_MS)
    return () => window.clearTimeout(timer)
  }, [hovered, focused, onDismiss])

  return (
    <div
      className="remember-pill save-skill-pill"
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      onFocus={() => setFocused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false)
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') onDismiss()
      }}
    >
      <button
        type="button"
        title="Draft a reusable workflow to review before saving"
        onClick={() => {
          onDismiss()
          window.dispatchEvent(new CustomEvent('collie:compose-command', { detail: SKILL_REQUEST }))
        }}
      >
        <Workflow size={16} aria-hidden="true" />
        Save as skill
      </button>
      <button type="button" aria-label="Dismiss skill suggestion" onClick={onDismiss}>
        <X size={14} aria-hidden="true" />
      </button>
    </div>
  )
}
