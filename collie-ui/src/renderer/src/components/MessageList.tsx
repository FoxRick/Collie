import { memo, useLayoutEffect, useRef, useState } from 'react'
import type { CollieMessage, Conversation } from '../lib/ipc'
import { useT } from '../lib/i18n'
import MessageBubble from './MessageBubble'
import { stableMarkdownStreamText, visibleStreamText } from '../lib/stream'

interface Props {
  revealId?: string
  branch?: Conversation['branch']
  branches?: Conversation[]
  branchBlock?: string
  firstOrdinal?: number
  onBranch?: (message: CollieMessage) => void
  messages: CollieMessage[]
  streamText: string
  streaming?: boolean
  activityLabel?: string
  cardPreview?: { card_type: string; card_data: Record<string, unknown> } | null
}

// Long conversations render in windows so the DOM stays light (Step 49).
const WINDOW_SIZE = 100

function MessageList({ revealId, branch, branches, branchBlock, firstOrdinal, onBranch, messages, streamText, streaming = false, activityLabel, cardPreview }: Props): React.JSX.Element {
  const endRef = useRef<HTMLDivElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const shouldFollowRef = useRef(true)
  const [visibleCount, setVisibleCount] = useState(WINDOW_SIZE)
  const [following, setFollowing] = useState(true)
  const lastId = messages.length > 0 ? messages[messages.length - 1].id : ''
  const t = useT()

  useLayoutEffect(() => {
    if (shouldFollowRef.current) {
      endRef.current?.scrollIntoView({ behavior: 'auto', block: 'end' })
    }
  }, [lastId, messages, streamText, streaming, cardPreview])

  const revealed = useRef('')
  useLayoutEffect(() => {
    if (!revealId || revealed.current === revealId) return
    const index = messages.findIndex(message => message.id === revealId)
    if (index < 0) return
    shouldFollowRef.current = false
    setFollowing(false)
    if (messages.length - index > visibleCount) {
      setVisibleCount(messages.length - index)
      return
    }
    revealed.current = revealId
    const element = document.getElementById(`source-${revealId}`)
    element?.scrollIntoView({ block: 'center' })
    element?.focus({ preventScroll: true })
  }, [messages, revealId, visibleCount])

  const visibleStream = stableMarkdownStreamText(visibleStreamText(streamText))
  const hidden = Math.max(0, messages.length - visibleCount)
  const visible = hidden > 0 ? messages.slice(hidden) : messages

  return (
    <div
      ref={scrollRef}
      className="chat-transcript flex-1 overflow-y-auto px-4 py-4"
      tabIndex={0}
      aria-label="Chat history"
      onWheel={(event) => {
        // Pause before the next text paint, not after its resulting scroll event.
        if (event.deltaY < 0) {
          shouldFollowRef.current = false
          setFollowing(false)
        }
      }}
      onKeyDown={(event) => {
        if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) {
          shouldFollowRef.current = false
          setFollowing(false)
        }
      }}
      onScroll={() => {
        const element = scrollRef.current
        if (!element) return
        shouldFollowRef.current =
          element.scrollHeight - element.scrollTop - element.clientHeight <= 1
        setFollowing(shouldFollowRef.current)
      }}
    >
      <div
        className="mx-auto flex max-w-3xl flex-col gap-3"
        role="log"
        aria-live="polite"
        aria-label="Conversation"
      >
        {hidden > 0 && (
          <button
            onClick={() => setVisibleCount((count) => count + WINDOW_SIZE)}
            className="mx-auto rounded-full border px-4 py-1.5 text-xs font-medium"
            style={{ borderColor: 'var(--collie-border)', color: 'var(--collie-text-muted)' }}
          >
            {t('chat.digUp', { count: Math.min(hidden, WINDOW_SIZE), hidden })}
          </button>
        )}
        {visible.map((msg) => (
          <div key={msg.id} id={`source-${msg.id}`} tabIndex={-1}>
          {firstOrdinal && firstOrdinal > 1 && msg.copied_ordinal === firstOrdinal && (
            <p className="text-xs text-center">Using recent context from here</p>
          )}
          {msg.copied_ordinal ? (
            <div className={`message-row message-row--${msg.role}`}>
              <div className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                <div className="message-bubble max-w-[80%] whitespace-pre-wrap break-words px-4 py-3 text-[15px] leading-relaxed">{msg.content}</div>
              </div>
            </div>
          ) : <MessageBubble
            role={msg.role}
            content={msg.content}
            cardType={msg.card_type}
            cardData={msg.card_data}
            attachments={msg.attachments}
            taskState={msg.task_state}
          />}
          {(msg.branchable || branches?.some(c => c.branch?.anchor_id === msg.id)) && (
            <details className="mt-1 ml-3 text-xs" style={{ color: 'var(--collie-text-muted)' }}>
              <summary className="cursor-pointer w-fit rounded px-1 py-1" aria-label="More actions for this reply">More</summary>
              <div className="flex flex-wrap items-center gap-3 p-2">
                {msg.branchable && onBranch && <button type="button" disabled={!!branchBlock}
                  className="rounded border px-3 py-1 disabled:opacity-60" onClick={() => onBranch(msg)}>
                  Branch from here
                </button>}
                {branchBlock && msg.branchable && <span>{branchBlock}</span>}
                {branches?.filter(c => c.branch?.anchor_id === msg.id).map(c =>
                  <a className="underline" key={c.id} href={`#chat/${c.id}/`}>{c.title}</a>)}
              </div>
            </details>
          )}
          {branch && msg.copied_ordinal === branch.copied_count && (
            <div className="my-4 border-t pt-3 text-center text-xs" style={{ borderColor: 'var(--collie-border)', color: 'var(--collie-text-muted)' }}>
              {branch.parent_id
                ? <a className="underline" href={`#chat/${branch.parent_id}/${branch.anchor_id}`}>View original reply · {branch.parent_title}</a>
                : 'Original unavailable'}
              {branch.omitted_count > 0 && <p className="mt-1">This copy leaves out {branch.omitted_count} {branch.omitted_count === 1 ? 'item' : 'items'}.</p>}
            </div>
          )}
          </div>
        ))}
        {(visibleStream || cardPreview) && (
          <MessageBubble
            role="assistant"
            content={visibleStream}
            streaming={streaming}
            settled={false}
            cardType={cardPreview?.card_type ?? null}
            cardData={cardPreview?.card_data ?? null}
          />
        )}
        {streaming && !visibleStream && (
          <div className="chat-activity collie-thinking" role="status">
            <span className="collie-thinking-dots" aria-hidden="true"><i /><i /><i /></span>
            <span>{activityLabel || t('chat.thinking')}</span>
          </div>
        )}
        <div ref={endRef} />
      </div>
      {!following && (
        <button type="button" className="chat-jump-latest" onClick={() => {
          shouldFollowRef.current = true
          setFollowing(true)
          endRef.current?.scrollIntoView({ behavior: 'auto', block: 'end' })
        }}>↓ Jump to latest</button>
      )}
    </div>
  )
}

export default memo(MessageList)
