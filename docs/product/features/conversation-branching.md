# Branch a personal conversation

**Status** — Implemented for desktop preview, off by default. Set
`COLLIE_BRANCHING=1` in the desktop launch environment to enable creation.
Schema 19 installs on upgrade. Reading, deleting and continuing existing
branches work with the flag off. Do not downgrade a database with copies.

Only persisted personal desktop chats created with recorded desktop origin
qualify. Pre-upgrade chats have no verified origin and stay ineligible.
The core requests a one-time approval under Ask. Switching back to an ordinary chat restores its saved folder selection.
Send or clear composer drafts and files before branching. After a lost
response, **Retry branch** reuses the saved request ID. Check Recents before
dismissing an unresolved request.

The local copy can outlive a deleted or newly private source. A copied
message is plain text even when it contains Markdown. New turns use current
personal memory and settings. For an explicit cross-chat lookup, start a
new request with wording such as “Search previous chats” or “Read my other
conversations”. This preview recognizes a limited set of English requests.
The release checklist below still requires packaged Windows verification
and review of retention, eligibility and limits.

## What the user gets

Choose **Branch from here** on a saved reply to explore another direction.
For example, after comparing train routes, the user can keep planning the
Paris trip in the original and ask about Lyon in a branch. Both chats include
the comparison. Only the original includes later Paris bookings. Creating the
branch sends nothing and cannot undo a booking.

Start with an independent local copy of the visible text through the selected
reply, inclusive. A branch is an ordinary unpinned chat with its own history,
plus a link back. Two deliberate branches at the same reply are valid.
Defer editing a prompt, regenerating an answer, merging, tree navigation,
automatic branching by tools and shared-session branching.

## Desktop experience

1. In [MessageList](../../../collie-ui/src/renderer/src/components/MessageList.tsx)
   put a keyboard-accessible action in the saved reply's More menu, including
   replies revealed by loading older messages. Bind the database ID from
   the saved row. The separate streaming bubble has no action. Offer it on
   nonempty assistant text without a card, including historical status text
   such as “Stopped.” A saved row makes no claim about task success.
   Disable while work or approval is outstanding with an explanation.
2. Show **Start a new chat from this reply?** and a short local excerpt.
   “This saves a separate copy of the conversation text up to this reply.
   Files and interactive cards stay here. Deleting this chat later won't
   delete the copy. Actions already taken still count.” Offer **Cancel**
   and **Create branch**. Restore focus on cancel. Require the user to send or clear the draft and attachments first.
3. Disable repeat submission, announce progress and wait for commit.
   [ChatScreen](../../../collie-ui/src/renderer/src/screens/ChatScreen.tsx)
   refreshes the list and uses openConversation with the new ID and no
   project. Guard against stale responses with the navigation token. If the
   user moved away, offer **Open branch** without switching them back.
   Open at the latest message, focus an empty composer and announce success.
4. Use **Branch of <title>** (bounded like rename, with a single prefix on
   nested branches). Show it in Recents, with a divider after the copied
   text and **View original reply** using the existing #chat link format.
   Resolve the current parent title and reveal the anchor across transcript
   windows. Show **Original unavailable** for a missing or inaccessible
   parent. In the parent, list direct branches for that reply in its menu.
   Rename, pin, archive and subsequent messages affect only the chosen chat.

## Why copy the text

[Conversation storage](../../../collie-core/collie_core/db_domains/conversations.py)
lists messages per conversation in (created_at, rowid) order and deletes
dependent records explicitly. A parent pointer alone would require recursive
reads for rendering, search and context, plus retention of deleted ancestors.
Copying costs storage proportional to the chosen prefix but keeps each chat
readable even if every ancestor disappears.

There are two histories. [IPC](../../../collie-core/collie_core/ipc/server.py)
reads SQLite for display and can refresh shopping cards from live data.
[Runtime](../../../collie-core/collie_core/runtime.py) routes desktop turns
through process_direct, while the [engine](../../../collie-core/collie_core/engine/turns.py)
loads session history for model input. Copying only database rows would leave
the model unaware of the branch. Cloning the engine session could include
later turns, tool traffic and summaries. The existing
[handoff](cross-session-context.md) starts work immediately from a brief.
Keep that behavior separate.

## Core contract

Add a typed branchConversation call to the [renderer client](../../../collie-ui/src/renderer/src/lib/ipc.ts)
and register branch_conversation on the existing desktop IPC path. Accept only
source_conversation_id, through_message_id and a fresh request_id (UUID per
confirmation). Return the committed conversation, copied text count and
omitted item count. Never accept transcript text, target IDs, scope or session
state from the caller. Extend list/get responses with a small branch descriptor
and mark eligible saved messages with `branchable`, resolving links only for accessible rows. Keep
lineage local and out of model input, sync, telemetry and diagnostic logs.

- Require an explicit local user gesture and the central reversible local-write
  policy. Apply the [personal chat checks](../../../collie-core/collie_core/cross_session.py)
  to the durable source. Also reject archived chats, ghost sessions,
  messenger mappings, shared archives and handoff children. Require positive
  desktop provenance. If legacy origin cannot be established, hide the action
  and reject the command. Never convert [temporary chat](temporary-chat.md).
- Serialize admission with send, approval, background work and deletion for
  this source. Reject active or queued turns, running specialists and pending
  approvals. Keep the guard through commit. Never stop work to make a copy.
  Recheck durable eligibility and anchor ownership inside the transaction.
- In a separate additive migration introduce conversation_branches with
  child_id (primary key referencing conversations), nullable parent_id and
  anchor_id, copied_count, omitted_count and a unique request_id. Index
  (parent_id, anchor_id). Add a nullable copied_ordinal to messages, unique
  within each conversation for non-null values. Old rows need no backfill.
  Add a branch_request_tombstones table keyed only by deleted request UUID.
  Extend storage domain ownership tests for both tables.
- Implement one CollieDB operation using _write_immediate off the event loop.
  Resolve the anchor by both IDs. Select the inclusive prefix with the same
  two-column ordering as get_messages, resolving rowid inside this transaction
  only. Insert a fresh conversation and fresh message IDs, preserving source
  timestamps and inserting ties in order. Insert lineage in the same commit.
  Use connection-level statements throughout since create_conversation and
  add_message each open their own write scope. Never update parent recency.
- Copy only nonblank user and assistant content, role and timestamp. Keep
  captions, omit card rows and attachment payloads, count omissions and show
  a notice. Render copied content as inert text, including file links and
  embedded image URLs. Never hydrate controls or fetch media from that text.
  Drop tool fields, task snapshots, token counts and all other metadata.
  Enforce limits of 500 scanned rows and 1 MiB of UTF-8 text, enforced
  during reading. Reject larger copies with an earlier-reply suggestion.
  Nested branches copy the immediate transcript once, renumbering ordinals.
- Make copied rows visible in the child transcript and explicit child
  snapshots. Exclude them from broad message search and cross-chat keyword
  matches before limiting results to avoid duplicate hits. Keep inherited
  text out of automatic sharing, memory extraction and activity counters.

## Model context and permissions

On each desktop turn, load the child's ordered copied rows locally. At initial
message assembly prepend them to child session history as quoted, role-labelled
historical evidence in a separate user-context message. Use a fixed instruction
that only the new request can initiate work. Never insert transcript text into
the system prompt. The [branch adapter](../../../collie-core/collie_core/engine/branching.py) inserts
the extra message during transcript assembly so it stays out of early saves,
checkpoints and consolidation. Only new turns
belong in collie:<child_id>. This avoids a second durable write at creation
and works on cold start. Verify the same boundary on retry and continuation.

Reserve space for the new request, tools and recent child history first.
Use the remaining history budget for the newest contiguous copied exchanges
ending at the anchor. If earlier text falls out, show **Using recent context**
with the first included message. If the selected reply itself cannot fit,
block before dispatch and offer a shorter starting point or another model.
Fail closed on missing ordinals. Never repair from the parent's current state.

The cutoff applies to copied conversation history. Current files, account
settings and personal memory can still reflect later events. Explain this in
the confirmation details. Suppress automatic recent-chat history for branch
turns and require a fresh explicit request for cross-chat retrieval. Branching
is neither a private sandbox nor a rewind of external state.

Start with no project and the normal workspace-only file scope. ChatScreen
holds file scope across chats, so explicitly isolate the branch selection on
open and reopen, including after full access elsewhere. Enforce it in core
until a fresh choice is made. Preserve Plan for a Plan source, otherwise use
the ordinary Execute default. Display the current global approval preset
without changing it. Re-evaluate every new action centrally. Never transfer
grants, approvals, plans, runs, browser or computer sessions, Things, undo
records, routines, connector handles or handoff reservations.

## Recovery and deletion

| Condition | Expected result |
| --- | --- |
| Missing, private, foreign or stale anchor | Generic unavailable response, no excerpt or partial copy. Refresh the source. |
| Busy source or policy denial | Explain the block. Allow manual retry when eligible. Never queue creation. |
| Double click, lost reply or restart | Retain the pending UUID and source/anchor IDs locally until resolved. On retry return the existing accessible child for the same tuple before attempting a new insert. Reject mismatched reuse. |
| Disk full or interrupted transaction | Roll back all rows. Reconcile by request ID after reconnect. A failed list refresh offers another open attempt. |
| Parent deletion | Warn that independent copies survive. Null direct children's parent and anchor links before deleting messages. Keep their local copied text and context. |
| Child deletion | Apply normal cancellation and session cleanup, detach descendants and remove its lineage. Retain a content-free request UUID tombstone atomically so late retries cannot recreate it. |

For a detached parent, return unavailable on replay and direct the user to
Recents. Never infer ancestry by matching titles. The confirmation warns that copies survive later privacy changes.
Private chats lose their lineage links on refresh.

## Verification and rollout

1. **Storage first.** Test a previous-version database and fresh SQLite.
   Force tied timestamps, a foreign ID, mixed cards and captions, nested
   copies, both limits, simultaneous duplicate requests, different requests
   at one anchor, rollback after each insert and deletion in both orders.
   Assert source rows and updated_at are identical. Check foreign keys,
   tombstones and restart recovery.
2. **Core behind a default-off flag.** Exercise real IPC and a recording fake
   provider. Put unique markers before and after the anchor, in a tool result
   and in a parent summary. Creation issues zero calls. After restart the
   first and second prompts contain the eligible prefix exactly once, no
   excluded markers and only the child's follow-ups. Inspect checkpoint and
   memory inputs. Test small budgets, cancellation, busy/delete races, forged
   origins, denied writes, permission prompts and full-access isolation.
3. **Desktop preview.** Test keyboard and screen-reader labels, old windows,
   disabled streaming, draft handling, navigation during creation, lost
   responses, restart, source reveal, inert links and independent search.
   On packaged Windows repeat offline creation, reconnect, send divergent
   follow-ups, then delete the source and continue the child.
4. **Release gate.** Enable creation only after all checks pass and reviewers
   accept retention, eligibility and size limits. Disable both UI and command
   on regression. Keep readers, deletion and context support for existing
   branches. Block sending if context integrity is uncertain. Avoid downgrade
   to builds that ignore branch metadata. Update shipped behavior and the
   project map when implementation lands.
