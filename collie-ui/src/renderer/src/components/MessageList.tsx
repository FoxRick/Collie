import { memo, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { CollieMessage, Conversation } from '../lib/ipc'
import { useT } from '../lib/i18n'
import MessageBubble from './MessageBubble'
import { stableMarkdownStreamText, visibleStreamText } from '../lib/stream'

interface Props {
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
const WINDOW_SIZE = 40

function MessageList({ branch, branches, branchBlock, firstOrdinal, onBranch, messages, streamText, streaming = false, activityLabel, cardPreview }: Props): React.JSX.Element {
  const endRef = useRef<HTMLDivElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const jumpRequested = useRef(false)
  const shouldFollowRef = useRef(true)
  // A null start tracks the live tail. An explicit start stays put as
  // messages arrive, even when the reader is on the very first page.
  const [page, setPage] = useState<{ start: number; target?: string } | null>(null)
  const latest = Math.max(0, messages.length - WINDOW_SIZE)
  const start = Math.min(page?.start ?? latest, latest)
  const end = Math.min(messages.length, start + WINDOW_SIZE)
  const hasNewer = end < messages.length
  const t = useT()

  function goTo(start: number, target: string): void {
    shouldFollowRef.current = false
    setPage({ start: Math.min(latest, Math.max(0, start)), target })
  }

  useLayoutEffect(() => {
    if (jumpRequested.current) {
      jumpRequested.current = false
      scrollRef.current?.focus({ preventScroll: true })
      endRef.current?.scrollIntoView({ behavior: 'auto', block: 'end' })
      return
    }
    if (!page?.target) return
    const target = document.getElementById(`source-${page.target}`)
    target?.focus({ preventScroll: true })
    target?.scrollIntoView({ block: 'center' })
  }, [page])

  useLayoutEffect(() => {
    if (shouldFollowRef.current) {
      endRef.current?.scrollIntoView({ behavior: 'auto', block: 'end' })
    }
  }, [messages, streamText, streaming, cardPreview])

  useLayoutEffect(() => {
    const showSource = (event: Event): void => {
      const id = (event as CustomEvent<string>).detail
      const index = messages.findIndex((message) => message.id === id)
      if (index < 0) return
      goTo(index - Math.floor(WINDOW_SIZE / 2), id)
    }
    window.addEventListener('collie-source-message', showSource)
    return () => window.removeEventListener('collie-source-message', showSource)
  }, [messages])

  const visibleStream = hasNewer ? '' : stableMarkdownStreamText(visibleStreamText(streamText))
  // Retain only cards the reader interacted with. Their component state
  // includes pending requests, local checkmarks and one-time undo handles.
  // ChatScreen keys this list by conversation, so nothing survives a switch.
  const [usedCards, setUsedCards] = useState<Set<string>>(() => new Set())
  const rows = useMemo(() => {
    const visible = messages.slice(start, end)
    if (!usedCards.size) return visible
    const hidden = messages.filter((msg, i) =>
      (i < start || i >= end) && msg.card_type && usedCards.has(msg.id))
    return visible.concat(hidden)
  }, [messages, start, end, usedCards])

  function retainCard(id: string): void {
    setUsedCards(current => current.has(id) ? current : new Set(current).add(id))
  }

  function pause(): void {
    shouldFollowRef.current = false
    setPage(current => current ?? { start })
  }

  return (
    <div
      ref={scrollRef}
      className="chat-transcript flex-1 overflow-y-auto px-4 pt-4"
      role="region"
      tabIndex={0}
      aria-label="Chat history"
      onWheel={(event) => {
        // Pause before the next text paint, not after its resulting scroll event.
        if (event.deltaY < 0) {
          pause()
        }
      }}
      onKeyDown={(event) => {
        if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) {
          pause()
        }
      }}
      onScroll={() => {
        const element = scrollRef.current
        if (!element) return
        if (hasNewer || element.scrollHeight - element.scrollTop - element.clientHeight > 1) {
          pause()
        } else {
          shouldFollowRef.current = true
          setPage(null)
        }
      }}
    >
      <div
        className="mx-auto flex max-w-3xl flex-col gap-3"
        role="log"
        aria-live="polite"
        aria-label="Conversation"
      >
        {start > 0 && (
          <button
            type="button"
            onClick={() => goTo(start - WINDOW_SIZE, messages[start - 1].id)}
            className="mx-auto rounded-full border px-4 py-1.5 text-xs font-medium"
            style={{ borderColor: 'var(--collie-border)', color: 'var(--collie-text-muted)' }}
          >
            {t('chat.digUp', { count: Math.min(start, WINDOW_SIZE), hidden: start })}
          </button>
        )}
        {rows.map((msg, index) => (
          <div
            key={msg.id}
            hidden={index >= end - start}
            tabIndex={-1}
            id={index < end - start ? `source-${msg.id}` : undefined}
            onClickCapture={msg.card_type ? () => retainCard(msg.id) : undefined}
          >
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
        {hasNewer && (
          <button type="button" className="mx-auto rounded-full border px-4 py-1.5 text-xs font-medium"
            onClick={() => goTo(end, messages[end].id)}>
            {t('chat.newer', { count: Math.min(messages.length - end, WINDOW_SIZE) })}
          </button>
        )}
        {/* Paging must not reset a live card's checkmarks or in-flight save. */}
        {(visibleStream || cardPreview) && (
          <div hidden={hasNewer}>
            <MessageBubble
              role="assistant"
              content={visibleStream}
              streaming={streaming}
              settled={false}
              cardType={cardPreview?.card_type ?? null}
              cardData={cardPreview?.card_data ?? null}
            />
          </div>
        )}
        {!hasNewer && streaming && !visibleStream && (
          <div className="chat-activity collie-thinking" role="status">
            <span className="collie-thinking-dots" aria-hidden="true"><i /><i /><i /></span>
            <span>{activityLabel || t('chat.thinking')}</span>
          </div>
        )}
        {/* Keep bottom spacing inside the scroll target so following reaches the true bottom. */}
        <div ref={endRef} className="h-4" />
      </div>
      {page && (
        <button type="button" className="chat-jump-latest" onClick={() => {
          shouldFollowRef.current = true
          jumpRequested.current = true
          setPage(null)
        }}>↓ Jump to latest</button>
      )}
    </div>
  )
}

export default memo(MessageList)
